"""Remedy text names the data-home file the gateway reads, wherever ``KIROCREW_HOME`` points.

The model-error remedy tells an operator to edit ``config.json``. That file is the one in
the data home, which ``KIROCREW_HOME`` moves; with the variable unset the remedy names
``~/.kiro/crew/config.json``, the default install's file.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew.acp import transport_errors_model


@pytest.mark.parametrize(
    "data_home, shown",
    [
        (None, "~/.kiro/crew/config.json"),
        ("home/instances/two", "~/instances/two/config.json"),
        ("otherhome", "<tmp>/otherhome/config.json"),
    ],
    ids=["unset", "under-home", "elsewhere"],
)
def test_the_model_remedy_names_the_config_json_the_gateway_reads(
    data_home, shown, monkeypatch, tmp_path
):
    root = tmp_path.resolve()
    home = root / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    if data_home is None:
        monkeypatch.delenv("KIROCREW_HOME")
    else:
        monkeypatch.setenv("KIROCREW_HOME", str(root / data_home))
    if shown.startswith("<tmp>/"):
        shown = str(root.joinpath(*shown.split("/")[1:]))

    assert transport_errors_model._auto_remedy(None) == (
        f"(2) set agent.model to 'auto' in {shown}, or (3) "
    )
