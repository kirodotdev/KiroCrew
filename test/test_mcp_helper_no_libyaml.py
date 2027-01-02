"""Helper servers keep PyYAML's C extension (libyaml) out (``kiro_crew/__init__``).

PyYAML's package import loads ``yaml._yaml`` when it is installed, and each helper
then maps libyaml for nothing: no code in ``src/`` uses the C loader or dumper.
That premise is checked here, so a new user of the C classes fails this file
instead of breaking in a helper server.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys

import pytest
import source_corpus
from test_mcp_slim_entry import SRC, _child_env

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.xdist_group(name="mcp_helper_no_libyaml")

#: The names PyYAML defines only with libyaml (``yaml.cyaml``), and its flag.
_C_YAML = re.compile(
    r"\b(?:CBaseLoader|CSafeLoader|CFullLoader|CUnsafeLoader|CLoader|CBaseDumper|CSafeDumper"
    r"|CDumper|CParser|CEmitter|__with_libyaml__)\b|yaml\.cyaml|yaml\._yaml"
)


def test_no_source_uses_the_c_yaml_classes() -> None:
    hits = []
    part = ["Loader", "Dumper", "CParser", "CEmitter", "yaml"]  # looked for faster than the names
    for path, text in source_corpus.texts_with(part, _C_YAML, under="src"):
        if path.name == "__init__.py" and path.parent.name == "kiro_crew":
            continue  # the block itself names the module it keeps out
        for number, line in enumerate(text.splitlines(), 1):
            if _C_YAML.search(line):
                hits.append(f"{path.relative_to(SRC)}:{number}: {line.strip()}")
    assert not hits, "\n".join(hits)


@pytest.fixture(scope="module")
def yaml_states(tmp_path_factory: pytest.TempPathFactory) -> dict[str, list[bool]]:
    probe = """
import json, sys
states = {}
for command in ("mcp-work", "gateway"):
    # Re-import both packages, including removal of the helper's yaml._yaml blocker.
    for name in list(sys.modules):
        if name in ("kiro_crew", "yaml") or name.startswith(("kiro_crew.", "yaml.")):
            del sys.modules[name]
    sys.argv = ["kirocrew", command]
    import kiro_crew, yaml
    states[command] = [
        yaml.__with_libyaml__,
        sys.modules.get("yaml._yaml") is not None,
        yaml.safe_load("a: [1, 2]") == {"a": [1, 2]},
        yaml.safe_dump({"b": 1}).strip() == "b: 1",
    ]
print(json.dumps(states))
"""
    tmp_path = tmp_path_factory.mktemp("yaml-states")
    (tmp_path / "home").mkdir(exist_ok=True)
    done = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(tmp_path),
        env=_child_env(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-4000:]
    return json.loads(done.stdout)


def test_a_helper_server_keeps_libyaml_out_and_still_reads_yaml(
    yaml_states: dict[str, list[bool]],
) -> None:
    assert yaml_states["mcp-work"] == [False, False, True, True]


def test_another_command_keeps_libyaml_when_installed(yaml_states: dict[str, list[bool]]) -> None:
    import yaml

    with_c = yaml.__with_libyaml__
    assert yaml_states["gateway"] == [with_c, with_c, True, True]
