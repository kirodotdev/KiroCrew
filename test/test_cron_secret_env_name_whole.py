"""A cron secret grant's env-var name is judged whole.

``_SECRET_ENV_NAME_RE`` ends in ``$``, which also matches just before a final
newline, so every check of it uses ``fullmatch``: a grant key ending in a newline
is not an env-var name, and a protected name cannot pass the exact-name refusal
by carrying one.
"""

from __future__ import annotations

import pytest

from kiro_crew import cron_script_grants

NEWLINE = chr(10)


def test_a_well_formed_grant_is_accepted() -> None:
    cron_script_grants.validate_secret_env_grant({"API_TOKEN": "api-token"})


@pytest.mark.parametrize("key", ["API_TOKEN" + NEWLINE, "PATH" + NEWLINE])
def test_a_grant_key_with_a_trailing_newline_is_refused(key: str) -> None:
    with pytest.raises(ValueError, match="not a valid env-var name"):
        cron_script_grants.validate_secret_env_grant({key: "api-token"})


def test_a_resolved_key_with_a_trailing_newline_never_reaches_the_child() -> None:
    kept = cron_script_grants._filter_grant_env(
        {"API_TOKEN": "one", "OTHER_TOKEN" + NEWLINE: "two"}
    )
    assert kept == {"API_TOKEN": "one"}
