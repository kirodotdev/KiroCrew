"""The texts an owner reads about an app's host name no tool and no SDK call.

An owner reads these sentences on an app's page and in a chat: "remove it with
ctx.hosts.remove" or "check it with pod_host_ls" tells them nothing they can do. Every
sentence (a string constant of four or more words, docstrings left out) in the modules that
build what an app shows of a host, and in the Lightsail lane's own modules, is scanned.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import re

import pytest

MODULES = (
    "kiro_crew.apps.hosts_sdk",
    "kiro_crew.apps.host_pods_sdk",
    "kiro_crew.apps.host_pods_status_cache",
    "kiro_crew.cloud.lightsail",
    "kiro_crew.cloud.lightsail_engine",
    "kiro_crew.cloud.lightsail_sizes",
    "kiro_crew.cloud.iam_lightsail",
)

#: An SDK call (``ctx.``, ``hosts.remove(``) or an agent tool's name (``pod_host_ls``).
DEVELOPER_NAME = re.compile(
    r"\bctx\.|\bpod_host_[a-z]+\b|\bpod_(up|down|ls|status|restart|api|open|close)\b"
    r"|\bhosts\.(remove|launch|status|list|pod)\b"
)


def _sentences(module_name: str) -> list[tuple[int, str]]:
    tree = ast.parse(inspect.getsource(importlib.import_module(module_name)))
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docstrings.add(id(first.value))
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
        and len(node.value.split()) >= 4
    ]


@pytest.mark.parametrize("module_name", MODULES)
def test_no_owner_text_names_a_tool_or_an_sdk_call(module_name: str) -> None:
    found = [(line, text) for line, text in _sentences(module_name) if DEVELOPER_NAME.search(text)]
    assert not found, found


def test_the_scan_finds_a_developer_name() -> None:
    assert DEVELOPER_NAME.search("or remove it with ctx.hosts.remove")
    assert DEVELOPER_NAME.search("Check it with pod_host_ls.")
    assert not DEVELOPER_NAME.search("remove that host from this app")


def test_a_part_without_the_lightsail_lane_prints_no_policy(capsys) -> None:
    import argparse

    from kiro_crew import cli_cloud

    args = argparse.Namespace(lane="aws_ec2", part="node-policy", host_policies=False)
    assert cli_cloud._cloud_iam_policy(args) == 2
    out = capsys.readouterr()
    assert "Statement" not in out.out and "--lane aws_lightsail" in out.out + out.err
