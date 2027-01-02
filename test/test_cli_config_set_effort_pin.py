"""`config set` refuses an effort level, a role name or a model pin the loader does not read.

A Bot pin (`agents.<name>.reasoning_effort`, `agents.<name>.worker_reasoning_effort`), a
role effort (`agent.role_efforts.<role>`) and the Slack code channel default
(`slack.code_channel_defaults.reasoning_effort`) declare no enum. The loader keeps a level
there when it is one of `EFFORT_LEVELS` (after trimming a string) and reads anything else as
unset. The two role maps (`agent.role_models`, `agent.role_efforts`) are read role by role
from a list each, so a pin under another name is not read. A model pin that is not text
(`agent.role_models.<role>`, `agents.<name>.model`) is read as unset. The command refuses
all three, by dotted key or inside an object, and a name that holds a dot is still one name.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.cli_config_settings_checks import settings_value_error
from kiro_crew.config.loader_pipeline import ConfigDocument, build_config
from kiro_crew.config.schema import SCHEMA_REGISTRY
from kiro_crew.config.sections import BOT_BACKGROUND_ROLE, MEMBER_APPROVAL_MODES, ROLE_MODEL_KEYS
from kiro_crew.effort import EFFORT_LEVELS

BOT_KEY = "agents.default.reasoning_effort"
WORKER_KEY = "agents.default.worker_reasoning_effort"
SLACK_KEY = "slack.code_channel_defaults.reasoning_effort"
MODELS, EFFORTS = "agent.role_models", "agent.role_efforts"
LEVEL = "must be one of: (empty), " + ", ".join(EFFORT_LEVELS)
#: The roles each map's loader reads, and a value it keeps at one of them.
ROLES = {
    "role_models": ROLE_MODEL_KEYS,
    "role_efforts": (*ROLE_MODEL_KEYS, BOT_BACKGROUND_ROLE),
}
ROLE_VALUE = {"role_models": "model-x-1.5", "role_efforts": "low"}
UNREAD = {
    name: "not a role the loader reads; roles: " + ", ".join(roles) for name, roles in ROLES.items()
}
#: Names tried in each map: the roles of both lists, and spellings that are in neither.
ROLE_NAMES = (*ROLES["role_efforts"], "subagent-light", "Subagent", "nosuchrole", "a.b", "")
#: The refusals two older checks of the same walk give, for a Bot whose name holds a dot.
MODE = "approval_mode must be one of " + ", ".join(MEMBER_APPROVAL_MODES)
PICKER = settings_value_error("agent.model", "auto:jev")
BOT_MODEL = "agents.default.model"
NOT_TEXT = "must be a model id (text), or null for unset"


def _exit_code(home: Path, key: str, value: str, *, local: bool = False) -> int:
    """Run ``config set`` and return its exit code (0 when the command returns)."""
    from kiro_crew.cli_config import _config_cmd

    args = argparse.Namespace(config_action="set", key=key, value=value, file=None, local=local)
    with (
        patch("kiro_crew.cli_config.config_path", return_value=home / "config.json"),
        patch("kiro_crew.cli_config.config_local_path", return_value=home / "config.local.json"),
        patch("kiro_crew.config.loader.config_dir", return_value=home),
        patch("kiro_crew.cli_config.sel"),
    ):
        try:
            _config_cmd(args)
        except SystemExit as exc:
            return int(exc.code) if isinstance(exc.code, int) else 1
    return 0


def _home(tmp_path: Path, **document: object) -> Path:
    home = tmp_path / ".kirocrew"
    home.mkdir()
    document.setdefault("agents", {"default": {"kiro_agent": "kirocrew"}})
    document.setdefault(
        "agent",
        {"role_efforts": {"background": "low"}, "role_models": {"subagent": "model-x-1.5"}},
    )
    (home / "config.json").write_text(json.dumps(document), encoding="utf-8")
    return home


def _stored(home: Path) -> dict:
    return json.loads((home / "config.json").read_text(encoding="utf-8"))


def _build(data: dict) -> object:
    document = ConfigDocument(
        ticket=0, path=Path("config.json"), data=data, loaded=True, content_digest=None
    )
    return build_config(document)


SHAPES = (
    "agents.helper.reasoning_effort",
    "agents.helper.worker_reasoning_effort",
    "agent.role_efforts.background",
    SLACK_KEY,
)


def _loader_keeps(shape: str, value: object) -> str:
    """The level the loader keeps for *value* at *shape*, or ``""`` when it reads it as unset."""
    if shape.startswith("agents."):
        field = shape.split(".")[2]
        cfg = _build({"agents": {"helper": {"kiro_agent": "kirocrew", field: value}}})
        return str(getattr(cfg.agents["helper"], field))
    if shape.startswith("agent.role_efforts."):
        cfg = _build({"agent": {"role_efforts": {"background": value}}})
        return cfg.agent.role_efforts.get("background", "")
    cfg = _build({"slack": {"code_channel_defaults": {"reasoning_effort": value}}})
    return cfg.slack.code_channel_defaults.reasoning_effort or ""


#: Spellings of a level and of a non-level, one of each kind of JSON value.
VALUES: list[object] = [
    "low", "medium", "high", "xhigh", "max",
    " low ", "high\n", "lo", "hgih", "High", "MAX", "minimal", "none", "auto", "default",
    "", "   ", None, 0, 7, 1.5, True, False, ["low"], {"level": "low"},
]  # fmt: skip

_BOT = '{"a.b": {"kiro_agent": "kirocrew", %s}}'
REFUSALS = [
    (BOT_KEY, "lo", BOT_KEY, LEVEL),
    (BOT_KEY, "High", BOT_KEY, LEVEL),
    (BOT_KEY, "7", BOT_KEY, LEVEL),
    (BOT_KEY, '{"level": "low"}', BOT_KEY, LEVEL),
    (WORKER_KEY, "mediun", WORKER_KEY, LEVEL),
    ("agents.default", '{"kiro_agent": "kirocrew", "reasoning_effort": "lo"}', BOT_KEY, LEVEL),
    ("agents", _BOT % '"reasoning_effort": "lo"', "agents.a.b.reasoning_effort", LEVEL),
    (EFFORTS, '{"background": "lo"}', f"{EFFORTS}.background", LEVEL),
    (f"{EFFORTS}.background", "lo", f"{EFFORTS}.background", LEVEL),
    (SLACK_KEY, "lo", SLACK_KEY, LEVEL),
    ("slack.code_channel_defaults", '{"reasoning_effort": "lo"}', SLACK_KEY, LEVEL),
    (EFFORTS, '{"subagent-light": "low"}', f"{EFFORTS}.subagent-light", UNREAD["role_efforts"]),
    (EFFORTS, '{"background": "high", "a.b": "low"}', f"{EFFORTS}.a.b", UNREAD["role_efforts"]),
    (
        "agent",
        '{"role_efforts": {"nosuchrole": "low"}}',
        f"{EFFORTS}.nosuchrole",
        UNREAD["role_efforts"],
    ),
    (
        MODELS,
        '{"subagent-light": "model-x-1.5"}',
        f"{MODELS}.subagent-light",
        UNREAD["role_models"],
    ),
    (
        MODELS,
        '{"bot_background": "model-x-1.5"}',
        f"{MODELS}.bot_background",
        UNREAD["role_models"],
    ),
    ("agent", '{"role_models": {"a.b": "model-x-1.5"}}', f"{MODELS}.a.b", UNREAD["role_models"]),
    ("agents", _BOT % '"approval_mode": "bogus"', "agents.a.b.approval_mode", MODE),
    ("agents", _BOT % '"model": "auto:jev"', "agents.a.b.model", PICKER),
    (f"{MODELS}.subagent", "5", f"{MODELS}.subagent", NOT_TEXT),
    (MODELS, '{"subagent": 5, "background": "model-x-1.5"}', f"{MODELS}.subagent", NOT_TEXT),
    (BOT_MODEL, "true", BOT_MODEL, NOT_TEXT),
    (BOT_MODEL, '{"id": "model-x-1.5"}', BOT_MODEL, NOT_TEXT),
    ("agents", _BOT % '"model": [1]', "agents.a.b.model", NOT_TEXT),
]


@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize(("key", "value", "leaf", "message"), REFUSALS)
def test_unread_pin_is_refused_and_a_settled_config_keeps_every_byte(
    tmp_path: Path, capsys, key: str, value: str, leaf: str, message: str, local: bool
) -> None:
    home = _home(tmp_path)
    # A first write settles the file into the shape a write leaves; the refused one must
    # then leave every byte of it as it is.
    assert _exit_code(home, BOT_KEY, "low") == 0
    before = (home / "config.json").read_bytes()
    capsys.readouterr()

    code = _exit_code(home, key, value, local=local)

    assert code == 1
    assert f"{leaf}: {message}" in capsys.readouterr().err
    assert (home / "config.json").read_bytes() == before
    assert not (home / "config.local.json").exists()


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("value", VALUES, ids=repr)
def test_command_saves_a_value_only_when_the_loader_keeps_it_or_it_is_unset(
    shape: str, value: object
) -> None:
    saves = settings_value_error(shape, value) is None
    unset = value is None or (isinstance(value, str) and not value.strip())

    assert saves == (bool(_loader_keeps(shape, value)) or unset)


@pytest.mark.parametrize("value", VALUES, ids=repr)
def test_command_saves_a_model_pin_only_when_it_is_text_or_unset(value: object) -> None:
    role = {"role_models": {"subagent": value}}
    bots = {"helper": {"kiro_agent": "kirocrew", "model": value}}
    saves = value is None or isinstance(value, str)

    assert (settings_value_error("agent", role) is None) == saves
    assert (settings_value_error("agents", bots) is None) == saves
    if not saves:
        cfg = _build({"agent": role, "agents": bots})
        assert cfg.agent.role_models == {}
        assert cfg.agents["helper"].model == ""


@pytest.mark.parametrize("role_map", sorted(ROLES))
@pytest.mark.parametrize("name", ROLE_NAMES, ids=repr)
def test_command_saves_a_role_pin_only_when_the_loader_reads_the_role(
    role_map: str, name: str
) -> None:
    value = ROLE_VALUE[role_map]

    saves = settings_value_error(f"agent.{role_map}", {name: value}) is None
    kept = getattr(_build({"agent": {role_map: {name: value}}}).agent, role_map)

    assert saves == (name in kept)


@pytest.mark.parametrize(
    "entry",
    [e for e in SCHEMA_REGISTRY if e.type == "string" and "effort" in e.path and not e.enum_values],
    ids=lambda e: e.path,
)
def test_every_effort_key_with_no_declared_enum_is_held_to_a_level(entry) -> None:
    name = "background" if entry.path.startswith("agent.role_efforts.") else "helper"
    path = ".".join(name if part == "*" else part for part in entry.path.split("."))

    assert settings_value_error(path, "not-a-level") == LEVEL


def test_message_lists_the_values_as_the_bot_routes_do() -> None:
    from kiro_crew.dashboard.handlers.agents import _crew_effort_rejected

    message = settings_value_error(BOT_KEY, "bogus")

    assert message == _crew_effort_rejected("bogus").removeprefix("reasoning_effort ")


def test_refused_level_is_not_stored_when_the_load_rewrites_the_config(
    tmp_path: Path, capsys
) -> None:
    """The command loads the config before this check runs, and that load rewrites a
    document that holds a workspace as a bare path. The refused level is not stored and the
    stored one stays."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    home = _home(
        tmp_path,
        agents={"default": {"kiro_agent": "kirocrew", "reasoning_effort": "low"}},
        workspaces={"default": str(workspace)},
    )
    before = (home / "config.json").read_bytes()

    code = _exit_code(home, BOT_KEY, "lo")

    assert code == 1
    assert f"{BOT_KEY}: {LEVEL}" in capsys.readouterr().err
    assert (home / "config.json").read_bytes() != before
    assert _stored(home)["agents"]["default"]["reasoning_effort"] == "low"


@pytest.mark.parametrize(
    ("text", "expected"), [(level, level) for level in EFFORT_LEVELS] + [('""', ""), ("null", None)]
)
def test_control_a_level_or_unset_is_stored_as_written(
    tmp_path: Path, text: str, expected: object
) -> None:
    home = _home(tmp_path)

    assert _exit_code(home, BOT_KEY, text) == 0

    assert _stored(home)["agents"]["default"]["reasoning_effort"] == expected


def test_control_padded_level_is_stored_and_the_loader_keeps_the_level(tmp_path: Path) -> None:
    home = _home(tmp_path)

    assert _exit_code(home, BOT_KEY, '" low "') == 0

    assert _stored(home)["agents"]["default"]["reasoning_effort"] == " low "
    assert _build(_stored(home)).agents["default"].reasoning_effort == "low"


@pytest.mark.parametrize("role_map", sorted(ROLES))
def test_control_a_role_the_loader_reads_is_stored_in_each_map(
    tmp_path: Path, role_map: str
) -> None:
    home = _home(tmp_path)
    value = ROLE_VALUE[role_map]

    assert _exit_code(home, f"agent.{role_map}", json.dumps({"subagent_light": value})) == 0

    assert _stored(home)["agent"][role_map] == {"subagent_light": value}


def test_control_a_bot_whose_name_holds_a_dot_keeps_a_level(tmp_path: Path) -> None:
    home = _home(tmp_path)

    assert _exit_code(home, "agents", _BOT % '"reasoning_effort": "low"') == 0

    assert _stored(home)["agents"]["a.b"]["reasoning_effort"] == "low"
