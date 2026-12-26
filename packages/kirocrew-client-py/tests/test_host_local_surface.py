"""``kirocrew_client.host_local``: standard library only, and reachable from the package.

An app imports it in a backend that may have none of the HTTP clients' dependencies
loaded, and on a gateway with no ``kiro_crew`` at all, so importing it must load neither.
"""

from __future__ import annotations

import subprocess
import sys

import kirocrew_client
from kirocrew_client import host_local

from .host_local_waits import default_timeout


def test_importing_it_loads_no_client_dependency_and_no_kiro_crew() -> None:
    probe = (
        "import sys, kirocrew_client.host_local as h; "
        "bad = sorted(m for m in sys.modules if m.split('.')[0] in "
        "{'aiohttp', 'httpx', 'pydantic', 'kiro_crew'}); print(bad)"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]"


def test_the_package_serves_it_lazily() -> None:
    assert kirocrew_client.host_local is host_local
    assert "host_local" in kirocrew_client.__all__


def test_every_exported_name_resolves() -> None:
    for name in host_local.__all__:
        assert getattr(host_local, name) is not None, name


def test_importing_one_submodule_loads_no_other() -> None:
    probe = (
        "import sys, kirocrew_client.host_local.pools; "
        "print(sorted(m for m in sys.modules if m.startswith('kirocrew_client.')))"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    assert done.returncode == 0, done.stderr
    assert (
        done.stdout.strip() == "['kirocrew_client.host_local', 'kirocrew_client.host_local.pools']"
    )


def test_every_lazy_name_is_exported() -> None:
    assert sorted(host_local._LAZY) == sorted(host_local.__all__)
