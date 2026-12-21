"""`config set` refuses a value its reader does not read at three keys that declare no enum.

``decisions.nudge_wake.provider``: its reader (``NudgeWakeConfig.from_raw``) keeps a name of
``JUDGE_PROVIDERS`` after trimming outer spaces and folding case, and reads any other value as
``auto``. ``dashboard.user_role`` and ``dashboard.user_technical_level``: the loader keeps any
text, and the profile block a session starts with names nothing for a slug it does not know.
It knows a slug it has a phrase for and, for the role, ``other``, which it answers with the
person's own words when there are any. The command refuses any other value by dotted key or
inside an object, and saves a value the reader reads, ``null`` and a blank string as written.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.cli_config import _model_pin_error
from kiro_crew.cli_config_settings_checks import settings_value_error
from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.loader_pipeline import ConfigDocument, build_config
from kiro_crew.config.sections_decisions import NudgeWakeConfig
from kiro_crew.context import _build_user_profile_section
from kiro_crew.dashboard.handlers.core_config_schema import _EDITABLE_CONFIG

KEY = "decisions.nudge_wake.provider"
MODEL_KEY = "decisions.nudge_wake.llm_model"
ROLE_KEY = "dashboard.user_role"
LEVEL_KEY = "dashboard.user_technical_level"
SLUG_KEYS = (ROLE_KEY, LEVEL_KEY)
MESSAGES = {
    KEY: "must be one of: auto, jev, llm",
    ROLE_KEY: (
        "must be one of: (empty), developer, designer, product-manager, data-ml, it-ops, other"
    ),
    LEVEL_KEY: "must be one of: (empty), codes, somewhat-technical, non-technical",
}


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
    (home / "config.json").write_text(json.dumps(document), encoding="utf-8")
    return home


def _stored(home: Path) -> dict:
    return json.loads((home / "config.json").read_text(encoding="utf-8"))


def _loaded(data: dict) -> KiroCrewConfig:
    """The config the loader builds from the document *data*."""
    document = ConfigDocument(
        ticket=0, path=Path("config.json"), data=data, loaded=True, content_digest=None
    )
    return build_config(document)


def _kept(data: dict) -> str:
    """The provider the loader keeps for the document *data*."""
    return _loaded(data).decisions.nudge_wake.provider


def _block(key: str, value: object, **more: object) -> str:
    """The profile block for *value* stored at the slug *key*, with *more* dashboard keys."""
    leaf = key.rsplit(".", 1)[1]
    return _build_user_profile_section(_loaded({"dashboard": {leaf: value, **more}}))


def _listed(key: str, value: object) -> bool:
    """Whether Settings lists *value* for the slug *key*."""
    return isinstance(value, str) and value in _EDITABLE_CONFIG[key]["values"]


def _unset(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


#: Spellings of each name, words the reader takes as ``auto``, and one of each JSON type.
VALUES: list[object] = [
    "auto", "jev", "llm",
    "AUTO", "Jev", "LLM", "Llm",
    " auto ", "\tjev\n", "  llm",
    "", "   ", None,
    "llmm", "zzz", "jevv", "endpoint", "l l m", "auto jev", "session",
    7, 0, True, False, 1.5, ["llm"], {"name": "llm"},
]  # fmt: skip

#: Every slug Settings lists for either key, other spellings of them, words the block does
#: not know, and one of each JSON type.
SLUG_VALUES: list[object] = [
    *sorted({slug for key in SLUG_KEYS for slug in _EDITABLE_CONFIG[key]["values"]}),
    "   ", None,
    "Developer", " developer", "DEVELOPER", "Non-Technical", "non-technical ",
    "engineer", "nontechnical", "non_technical", "technical", "zzz",
    7, 0, True, False, 1.5, ["codes"], {"name": "codes"},
]  # fmt: skip

#: (a write that settles the file first, the refused key, the refused value, the leaf named)
REFUSALS = [
    ((KEY, "llm"), KEY, "zzz", KEY),
    ((KEY, "llm"), KEY, "llmm", KEY),
    ((KEY, "llm"), KEY, "l l m", KEY),
    ((KEY, "llm"), "decisions.nudge_wake", '{"provider": "zzz"}', KEY),
    ((KEY, "llm"), "decisions", '{"nudge_wake": {"provider": "zzz"}}', KEY),
    ((LEVEL_KEY, "codes"), LEVEL_KEY, "nontechnical", LEVEL_KEY),
    ((LEVEL_KEY, "codes"), LEVEL_KEY, "Non-Technical", LEVEL_KEY),
    ((ROLE_KEY, "designer"), ROLE_KEY, "engineer", ROLE_KEY),
    ((ROLE_KEY, "designer"), "dashboard", '{"user_role": "Developer"}', ROLE_KEY),
    ((LEVEL_KEY, "codes"), "dashboard", '{"user_technical_level": "codes "}', LEVEL_KEY),
]


@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize(("settle", "key", "value", "leaf"), REFUSALS)
def test_unread_value_is_refused_and_a_settled_config_keeps_every_byte(
    tmp_path: Path, capsys, settle: tuple[str, str], key: str, value: str, leaf: str, local: bool
) -> None:
    home = _home(tmp_path)
    # A first write settles the file into the shape a write leaves; the refused one must
    # then leave every byte of it as it is.
    assert _exit_code(home, *settle) == 0
    before = (home / "config.json").read_bytes()
    capsys.readouterr()

    code = _exit_code(home, key, value, local=local)

    assert code == 1
    assert f"{leaf}: {MESSAGES[leaf]}" in capsys.readouterr().err
    assert (home / "config.json").read_bytes() == before
    assert not (home / "config.local.json").exists()


@pytest.mark.parametrize("value", VALUES, ids=repr)
def test_command_saves_a_provider_only_when_the_reader_keeps_it_or_it_is_unset(
    value: object,
) -> None:
    saves = settings_value_error(KEY, value) is None
    kept = NudgeWakeConfig.from_raw({"provider": value}).provider
    folded = value.strip().lower() if isinstance(value, str) else None

    assert saves == (kept == folded or _unset(value))


@pytest.mark.parametrize("key", SLUG_KEYS)
@pytest.mark.parametrize("value", SLUG_VALUES, ids=repr)
def test_command_saves_a_slug_only_when_settings_lists_it_or_it_is_unset(
    key: str, value: object
) -> None:
    saves = settings_value_error(key, value) is None

    assert saves == (_listed(key, value) or _unset(value))


@pytest.mark.parametrize(
    ("key", "slug"),
    [
        (key, slug)
        for key in SLUG_KEYS
        for slug in _EDITABLE_CONFIG[key]["values"]
        if slug not in ("", "other")
    ],
)
def test_control_each_listed_slug_with_a_phrase_is_named_by_the_profile_block(
    key: str, slug: str
) -> None:
    assert _block(key, slug).startswith("[USER PROFILE]")


def test_control_other_reads_the_persons_own_words_or_nothing() -> None:
    assert _block(ROLE_KEY, "other") == ""
    assert "a made-up role" in _block(ROLE_KEY, "other", user_role_other="a made-up role")


@pytest.mark.parametrize("key", [KEY, *SLUG_KEYS])
def test_message_lists_the_values_settings_holds_the_key_to(key: str) -> None:
    listed = ", ".join(value or "(empty)" for value in _EDITABLE_CONFIG[key]["values"])

    assert settings_value_error(key, "zzz") == f"must be one of: {listed}" == MESSAGES[key]


@pytest.mark.parametrize(
    ("text", "expected", "kept"),
    [
        ("llm", "llm", "llm"),
        ("jev", "jev", "jev"),
        ("auto", "auto", "auto"),
        ("LLM", "LLM", "llm"),
        ('" jev "', " jev ", "jev"),
        ('""', "", "auto"),
        ("null", None, "auto"),
    ],
)
def test_control_a_kept_name_or_unset_is_stored_as_written(
    tmp_path: Path, text: str, expected: object, kept: str
) -> None:
    home = _home(tmp_path)

    assert _exit_code(home, KEY, text) == 0

    assert _stored(home)["decisions"]["nudge_wake"]["provider"] == expected
    assert _kept(_stored(home)) == kept


@pytest.mark.parametrize(
    ("key", "text", "expected", "read"),
    [
        (LEVEL_KEY, "non-technical", "non-technical", True),
        (ROLE_KEY, "it-ops", "it-ops", True),
        (ROLE_KEY, '""', "", False),
        (LEVEL_KEY, "null", None, False),
    ],
)
def test_control_a_listed_slug_or_unset_is_stored_as_written(
    tmp_path: Path, key: str, text: str, expected: object, read: bool
) -> None:
    home = _home(tmp_path)

    assert _exit_code(home, key, text) == 0

    assert _stored(home)["dashboard"][key.rsplit(".", 1)[1]] == expected
    assert bool(_build_user_profile_section(_loaded(_stored(home)))) is read


def test_control_a_stored_unknown_name_is_read_as_auto() -> None:
    assert _kept({"decisions": {"nudge_wake": {"provider": "zzz"}}}) == "auto"


def test_control_a_stored_unknown_slug_is_kept_and_named_by_nothing() -> None:
    config = _loaded({"dashboard": {"user_technical_level": "nontechnical"}})

    assert config.dashboard.user_technical_level == "nontechnical"
    assert _build_user_profile_section(config) == ""


def test_control_the_model_pin_keeps_its_own_refusal(tmp_path: Path, capsys) -> None:
    home = _home(tmp_path)
    expected = _model_pin_error(MODEL_KEY, "a/b")

    assert _exit_code(home, MODEL_KEY, "a/b") == 1

    assert expected
    assert f"{MODEL_KEY}: {expected}" in capsys.readouterr().err
