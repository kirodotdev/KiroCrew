"""An agent file whose name is not valid UTF-8 still gets its view (#57911).

On a filesystem that stores names as raw bytes, ``list_agents`` hands such a
file's name over with a surrogate escape. The projection writes that source
path into the alias digest and the alias's ownership record. A strict UTF-8
encode of either raised ``UnicodeEncodeError``, so the whole projection failed
and no kiro-cli session could start for ANY agent until the file was renamed.
"""

from __future__ import annotations

import json
import os
import sys
from types import SimpleNamespace

import native_skill_projection_helpers
import pytest

from kiro_crew.acp import skill_projection as projection

# The shared fixtures, bound here by name so pytest registers them for this module.
_no_eager_prune = native_skill_projection_helpers._no_eager_prune
_prune_on_every_spawn = native_skill_projection_helpers._prune_on_every_spawn
_end_projections_before_tmp_path_goes = (
    native_skill_projection_helpers._end_projections_before_tmp_path_goes
)
native_tree = native_skill_projection_helpers.native_tree

# ``caf\xe9.json`` as the OS hands it back: the lone 0xE9 byte becomes U+DCE9.
_UNDECODABLE = os.fsdecode(b"caf\xe9.json")

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="needs a filesystem that stores any byte name"
)


def test_an_undecodable_agent_file_name_does_not_fail_the_projection(native_tree, monkeypatch):
    _home, agents, project = native_tree
    monkeypatch.setattr(
        projection,
        "list_agents",
        lambda **kw: [
            SimpleNamespace(name="alpha", filename="alpha.json", scope="global"),
            SimpleNamespace(name="cafe", filename=_UNDECODABLE, scope="global"),
        ],
    )
    (agents / "alpha.json").write_text('{"name":"alpha"}', encoding="utf-8")
    try:
        (agents / _UNDECODABLE).write_text('{"name":"cafe"}', encoding="utf-8")
    except (OSError, UnicodeEncodeError):
        pytest.skip("this filesystem refuses a non-UTF-8 file name")

    raised: UnicodeError | None = None
    prepared = None
    try:
        prepared = projection.prepare_native_skill_projection(project, lease_agents=("alpha",))
    except UnicodeError as exc:
        raised = exc

    assert raised is None, f"one bad file name failed the projection for every agent: {raised}"
    assert prepared is not None
    assert set(prepared.aliases) >= {"alpha", "cafe"}
    assert (agents / f"{prepared.aliases['alpha']}.json").exists()
    assert (agents / f"{prepared.aliases['cafe']}.json").exists()
    record = json.loads(
        (projection._projection_metadata_dir() / f"{prepared.aliases['cafe']}.json").read_bytes()
    )
    assert record[projection._MANAGED_SOURCE].endswith(".json")

    again = projection.prepare_native_skill_projection(project, lease_agents=("alpha",))
    assert again is not None
    assert again.aliases == prepared.aliases, "the alias name is stable for the same path"
