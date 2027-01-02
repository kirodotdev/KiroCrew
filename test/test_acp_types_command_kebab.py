"""The kebab form of a ``use_aws`` operation name, and the time it takes to build.

``_normalize_to_kebab`` feeds ``AcpEvent.shell_command``, which the gate reads on the
event loop while a turn runs. A second pass written as ``([A-Z]+)([A-Z][a-z])`` gives the
same hyphens but rescans a run of capitals from every offset when no lowercase letter
follows. The tests hold the function to that pattern's output on every generated name,
and to linear thread CPU on a long run of capitals.
"""

from __future__ import annotations

import itertools
import random
import re

import pytest

from kiro_crew.acp.types import _command_from_tool_params, _normalize_to_kebab

#: The second pass written so that it consumes the run of capitals. Quadratic on a long
#: run, so it is only ever given the short names below.
_CONSUMING_SECOND_PASS = re.compile(r"([A-Z]+)([A-Z][a-z])")

#: One character per class the two passes tell apart (capital, lowercase, digit, the
#: hyphen the first pass inserts, another separator), plus a non-ASCII capital and
#: lowercase letter, which neither ``[A-Z]`` nor ``[a-z]`` matches.
_CLASSES = "ABab1-_Éé"
#: Characters a real or hostile name can hold, for the long seeded names.
_ALPHABET = "ABCXYZabcxyz0189-_.:/ ÉéİßΣσ"
_SEED = 20261224


def _kebab_by_consuming_pass(name: str) -> str:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", name)
    s = _CONSUMING_SECOND_PASS.sub(r"\1-\2", s)
    return s.lower()


def _generated_names() -> list[str]:
    """Every name of up to five class characters, then 4 000 seeded names of up to 64."""
    names = ["".join(t) for n in range(6) for t in itertools.product(_CLASSES, repeat=n)]
    rng = random.Random(_SEED)
    for _ in range(4_000):
        names.append("".join(rng.choices(_ALPHABET, k=rng.randint(0, 64))))
    return names


@pytest.mark.parametrize(
    ("name", "kebab"),
    [
        ("DeleteStack", "delete-stack"),
        ("send-command", "send-command"),
        ("ABCDef", "abc-def"),
        ("HTTPSProxyConfig", "https-proxy-config"),
        ("getV2Thing", "get-v2-thing"),
        ("S3API", "s3-api"),
        ("list_Buckets", "list_buckets"),
        ("Describe.DBInstances", "describe.db-instances"),
        ("DELETESTACK", "deletestack"),
        ("ÉCOLEStack", "école-stack"),
        ("", ""),
    ],
)
def test_a_name_has_its_kebab_form(name: str, kebab: str) -> None:
    assert _normalize_to_kebab(name) == kebab
    assert _kebab_by_consuming_pass(name) == kebab


def test_every_generated_name_gets_the_output_of_the_consuming_pass() -> None:
    names = _generated_names()
    differing = [
        (name, _kebab_by_consuming_pass(name), _normalize_to_kebab(name))
        for name in names
        if _normalize_to_kebab(name) != _kebab_by_consuming_pass(name)
    ]
    assert not differing, f"{len(differing)} of {len(names)} names differ, first: {differing[:3]}"


@pytest.mark.parametrize(
    ("head", "tail", "kebab_head"),
    [
        # A run of capitals and nothing else: the reported shape.
        ("", "", ""),
        # The same run after a lowercase letter and before a digit, so the first pass
        # inserts its hyphen and the run still has no lowercase letter after it.
        ("a", "9", "a-"),
    ],
    ids=["capitals", "capitals-between-lowercase-and-digit"],
)
def test_a_long_run_of_capitals_is_folded_in_linear_time(
    head: str, tail: str, kebab_head: str
) -> None:
    # The work is a regex scan, which no work counter sees, so the shared ramped
    # thread-CPU guard measures it. It reads the whole recovery, as the gate does.
    from conftest import assert_rejected_without_backtracking

    def name(capitals: int) -> str:
        return head + "A" * capitals + tail

    def kebab(capitals: int) -> str:
        return kebab_head + "a" * capitals + tail

    def reject(operation: str) -> None:
        capitals = len(operation) - len(head) - len(tail)
        command = _command_from_tool_params({"service_name": "ssm", "operation_name": operation})
        assert command == "aws ssm " + kebab(capitals)

    assert_rejected_without_backtracking(reject, name)
    # Reached only once the ramp held: a name the size of a large frame field.
    assert _normalize_to_kebab(name(102_400)) == kebab(102_400)
