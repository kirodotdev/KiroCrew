"""The lazy launcher's cache key does not move with a per-launch env nonce.

A launcher may re-stamp a nonce into a server's env at every session launch
(``agent_spec_format.volatile_env_keys``). The key keeps the nonce's name and leaves
out its value, as ``without_volatile_mcp_env`` does for identity digests, so the
server's recorded lists are reused across re-stamps; any other env value still
gives a new key.
"""

from __future__ import annotations

import pytest

from kiro_crew.acp.kas_mcp_lazy_launch import cache_key
from kiro_crew.agent_spec_format import volatile_env_keys

NONCE = sorted(volatile_env_keys())[0]


def _dict_entry(env: dict[str, str]) -> dict:
    return {"command": "creds-agent", "args": ["serve"], "env": env}


def _list_entry(env: dict[str, str]) -> dict:
    return {
        "name": "creds-agent",
        "command": "creds-agent",
        "args": ["serve"],
        "env": [{"name": k, "value": v} for k, v in env.items()],
    }


@pytest.mark.parametrize("shape", [_dict_entry, _list_entry], ids=["spec-map", "wire-array"])
def test_entries_differing_only_in_the_nonce_value_share_one_key(shape):
    first = cache_key(shape({NONCE: "nonce-1", "REGION": "us-west-2"}))
    second = cache_key(shape({NONCE: "nonce-2", "REGION": "us-west-2"}))
    assert first == second


@pytest.mark.parametrize("shape", [_dict_entry, _list_entry], ids=["spec-map", "wire-array"])
def test_entries_differing_in_another_env_value_get_two_keys(shape):
    first = cache_key(shape({NONCE: "nonce-1", "REGION": "us-west-2"}))
    second = cache_key(shape({NONCE: "nonce-1", "REGION": "eu-west-1"}))
    assert first != second


@pytest.mark.parametrize("shape", [_dict_entry, _list_entry], ids=["spec-map", "wire-array"])
def test_dropping_the_nonce_key_still_moves_the_key(shape):
    with_nonce = cache_key(shape({NONCE: "nonce-1", "REGION": "us-west-2"}))
    without = cache_key(shape({"REGION": "us-west-2"}))
    assert with_nonce != without
