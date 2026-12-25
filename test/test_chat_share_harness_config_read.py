"""How the dsh and goose account eras read a config file another program writes.

``providers.chat_share._load_harness_config`` takes a capped read of a regular file
and loads it with no aliases. A config it refuses is one the era cannot read:
``None`` from the dsh reader and ``""`` from the goose one, so that chat shares with
nothing and runs in its own process. Every other config reads as it did.
"""

from __future__ import annotations

import pytest
import yaml  # type: ignore[import-untyped]
from chat_runtime_sharing_helpers import _PlacementProvider, make_placement

from kiro_crew.acp_backends import ACP_BACKEND_DEEPSEEK, ACP_BACKEND_GOOSE
from kiro_crew.providers import chat_share
from kiro_crew.user_json import MAX_DOCUMENT_NESTING

CAP = 256 * 1024  # chat_share._HARNESS_CONFIG_MAX_BYTES, pinned here by value
PLAIN = "GOOSE_PROVIDER: openai\nOPENAI_HOST: https://a.example\ngw:\n  apiKeyEnv: GW_TOKEN\n"
PLAIN_NAMES = {"DEEPSEEK_API_KEY", "GW_TOKEN"}


def _alias_chain(depth: int = 16) -> str:
    """The issue's shape: each row names the row before it twice."""
    rows = ["l0: &l0 [a, a]"]
    rows += [f"l{n}: &l{n} [*l{n - 1}, *l{n - 1}]" for n in range(1, depth + 1)]
    return "\n".join(rows) + "\n"


def _nested(levels: int) -> str:
    """*levels* collections one inside the other (the top mapping is the first), no alias."""
    return "deep: " + "[" * (levels - 1) + "]" * (levels - 1) + "\n"


def _padded(size: int) -> str:
    """``PLAIN`` grown to exactly *size* bytes with a comment."""
    return PLAIN + "#" * (size - len(PLAIN) - 1) + "\n"


REFUSED = {
    "alias chain": PLAIN + _alias_chain(),
    "merge key naming an anchor": PLAIN + "base: &base {a: 1}\nuse:\n  <<: *base\n",
    "anchor used once": PLAIN + "a: &a 1\nb: *a\n",
    "one byte over the cap": _padded(CAP + 1),
    "nested one level past the loader's cap": PLAIN + _nested(MAX_DOCUMENT_NESTING + 1),
}
READ = {
    "plain": PLAIN,
    "anchor never used": PLAIN + "a: &a 1\n",
    "merge key with no alias": PLAIN + "use:\n  <<: {a: 1}\n",
    "exactly at the cap": _padded(CAP),
    "nested to the loader's cap": PLAIN + _nested(MAX_DOCUMENT_NESTING),
    "CRLF line ends": PLAIN.replace("\n", "\r\n"),
    "byte order mark": "\ufeff" + PLAIN,
}


@pytest.fixture
def eras(tmp_path):
    """Write one config as goose's ``config.yaml`` and as a dsh layer; answer both readers."""
    goose, dsh = (
        tmp_path / "goose" / "config" / "config.yaml",
        tmp_path / "dsh" / "cordis.patch.yml",
    )
    goose.parent.mkdir(parents=True)
    dsh.parent.mkdir()

    def read(config: bytes | None = None) -> tuple[set[str] | None, str]:
        if config is not None:
            goose.write_bytes(config)
            dsh.write_bytes(config)
        return (
            chat_share._dsh_key_env_names(dsh.parent),
            chat_share.goose_spawn_identity({"GOOSE_PATH_ROOT": str(tmp_path / "goose")}),
        )

    read.goose, read.dsh = goose, dsh  # type: ignore[attr-defined]
    return read


@pytest.mark.parametrize("config", REFUSED.values(), ids=REFUSED)
def test_a_config_the_loader_refuses_is_unreadable_to_both_eras(eras, config):
    assert eras(config.encode()) == (None, "")


@pytest.mark.parametrize("config", READ.values(), ids=READ)
def test_any_other_config_reads_as_it_did(eras, config):
    names, era = eras(config.encode())
    assert names == PLAIN_NAMES
    assert era.startswith("goose:") and era == eras(PLAIN.encode())[1]


@pytest.mark.parametrize("config", READ.values(), ids=READ)
def test_the_loaded_value_is_the_one_safe_load_gave(tmp_path, config):
    path = tmp_path / "config.yaml"
    path.write_bytes(config.encode())
    assert chat_share._load_harness_config(path) == yaml.safe_load(path.read_text(encoding="utf-8"))


def test_a_refused_config_keeps_two_chats_apart(eras, tmp_path):
    """The era is ``""``, never ``None``: ``None`` would key the chat on Kiro's sign-in."""
    eras(REFUSED["alias chain"].encode())
    goose_env, dsh_env = {"GOOSE_PATH_ROOT": str(tmp_path / "goose")}, {
        "DSH_HOME": str(tmp_path / "dsh")
    }
    assert chat_share._self_signed_era(ACP_BACKEND_DEEPSEEK, dsh_env) == ""
    assert chat_share._self_signed_era(ACP_BACKEND_GOOSE, goose_env) == ""
    one, two = (
        make_placement(
            provider=_PlacementProvider(backend=ACP_BACKEND_GOOSE),
            harness_era=chat_share._self_signed_era(ACP_BACKEND_GOOSE, goose_env),
        )
        for _ in range(2)
    )
    assert one.key != two.key


def test_an_empty_absent_or_undecodable_file_and_a_folder_answer_as_before(eras):
    assert eras(b"") == ({"DEEPSEEK_API_KEY"}, "")  # read, and names no provider
    assert eras(b"GOOSE_PROVIDER: \xff\n") == (None, "")  # not UTF-8
    eras.goose.unlink()
    eras.dsh.unlink()
    assert eras() == ({"DEEPSEEK_API_KEY"}, "")  # absent is not unreadable
    eras.goose.mkdir()
    eras.dsh.mkdir()
    assert eras() == (None, "")  # a folder where the file belongs: no raise


def test_a_link_to_a_regular_file_is_followed(eras, tmp_path):
    target = tmp_path / "real.yaml"
    target.write_text(PLAIN, encoding="utf-8")
    try:
        eras.goose.symlink_to(target)
        eras.dsh.symlink_to(target)
    except OSError:
        pytest.skip("this host cannot make a link")
    names, era = eras()
    assert names == PLAIN_NAMES and era.startswith("goose:")
    target.unlink()
    assert eras() == ({"DEEPSEEK_API_KEY"}, "")  # a dangling link reads as absent
