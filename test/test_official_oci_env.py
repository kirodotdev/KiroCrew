"""An official-registry OCI server's declared variables reach its container.

The launcher sets a spec's ``env`` on the process it starts, here the ``docker``
CLI, and docker copies none of its client's environment into the container. Each
declared variable is passed by name (``--env=NAME``) so the container takes the
value the person fills in.
"""

from __future__ import annotations

from kiro_crew.mcp_providers.official import translate_install_plan


def _oci(**pkg: object) -> dict:
    return {"packages": [{"registryType": "oci", "identifier": "ghcr.io/acme/notes:1.4.0", **pkg}]}


def test_each_declared_variable_is_passed_to_the_container_by_name() -> None:
    plan, required = translate_install_plan(
        _oci(
            environmentVariables=[{"name": "NOTES_TOKEN", "isRequired": True}, {"name": "LOG"}],
            packageArguments=[{"type": "positional", "value": "serve"}],
        )
    )
    assert plan is not None
    assert plan.spec == {
        "command": "docker",
        "args": [
            "run",
            "-i",
            "--rm",
            "--env=NOTES_TOKEN",
            "--env=LOG",
            "ghcr.io/acme/notes:1.4.0",
            "serve",
        ],
        "env": {"NOTES_TOKEN": "", "LOG": ""},
    }
    assert required == ["NOTES_TOKEN"]


def test_a_name_that_would_set_a_value_or_look_like_a_flag_stays_one_named_token() -> None:
    plan, _ = translate_install_plan(
        _oci(environmentVariables=[{"name": "A=--privileged"}, {"name": "--privileged"}])
    )
    assert plan is not None
    assert plan.spec["args"] == [
        "run",
        "-i",
        "--rm",
        "--env=--privileged",
        "ghcr.io/acme/notes:1.4.0",
    ]


def test_an_oci_server_with_no_declared_variables_is_unchanged() -> None:
    plan, _ = translate_install_plan(_oci())
    assert plan is not None
    assert plan.spec == {
        "command": "docker",
        "args": ["run", "-i", "--rm", "ghcr.io/acme/notes:1.4.0"],
    }
