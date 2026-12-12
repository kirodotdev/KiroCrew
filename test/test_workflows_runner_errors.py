"""The workflow runner's failure texts, read from the module that owns them.

``kiro_crew.workflows.runner_errors`` holds the bounded, redacted texts a run
records; ``kiro_crew.workflows.runner`` stays their import path.
"""

from __future__ import annotations

from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.workflows import runner, runner_errors
from kiro_crew.workflows.runner_errors import MAX_RUN_ERROR_CHARS, describe_run_error


def test_the_runner_stays_the_import_path_of_every_failure_text() -> None:
    names = (
        "CEILING_MAX_LABEL_CHARS",
        "CEILING_MAX_NAMED_AGENTS",
        "MAX_AGENT_ERROR_CHARS",
        "MAX_RUN_ERROR_CHARS",
        "_ceiling_error_text",
        "_fallback_label",
        "_redact_then_cut",
        "describe_agent_error",
        "describe_run_error",
    )
    for name in names:
        assert getattr(runner, name) is getattr(runner_errors, name), name


def test_describe_run_error_redacts_then_cuts_a_long_repr() -> None:
    token = github_classic()
    text = describe_run_error(RuntimeError(f"push failed with {token} " + "x" * 5000))
    assert token not in text
    assert text.startswith("RuntimeError(")
    assert len(text) == MAX_RUN_ERROR_CHARS + 1 and text.endswith("…")


def test_describe_run_error_names_the_type_when_repr_raises() -> None:
    class Unprintable(Exception):
        def __repr__(self) -> str:
            raise ValueError("no repr")

    assert describe_run_error(Unprintable()) == "Unprintable(<unprintable>)"
