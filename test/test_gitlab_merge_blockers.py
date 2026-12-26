"""GitLab ``detailed_merge_status`` blockers beyond the approval, CI and discussion gates.

GitLab's merge-request API documents these values as reasons an open MR cannot
merge. ``_GITLAB_MERGE_STATE_MAP`` reads each as ``blocked``, so the Changes panel
shows its merge-blocked banner and the full read takes the answer as settled,
instead of re-reading the MR as it does for ``unknown`` ("still computing").
"""

from __future__ import annotations

import pytest
from source_providers_helpers import _clear_shared_fetch_state  # noqa: F401
from source_providers_helpers import _mock_source_sel_fixture  # noqa: F401
from source_providers_helpers import _no_visibility_refresh_side_task  # noqa: F401

from kiro_crew.dashboard.handlers import source_providers as source

MR_URL = "https://gitlab.com/acme/repo/-/merge_requests/42"

# Documented open-MR blockers outside the approval, CI and discussion gates.
DOCUMENTED_BLOCKERS = [
    "commits_status",  # source branch must exist and contain commits
    "merge_time",  # may not be merged until the merge-after time
    "locked_paths",  # paths locked by other users must be unlocked
    "locked_lfs_files",  # locked LFS files must be unlocked
    "title_regex",  # the title must match the project's required pattern
    "security_policy_pipeline_check",  # a security policy's pipeline must pass first
]


@pytest.mark.asyncio
@pytest.mark.parametrize("detailed", DOCUMENTED_BLOCKERS)
async def test_full_payload_reads_a_documented_blocker_as_blocked(monkeypatch, detailed) -> None:
    monkeypatch.setattr(source, "_MERGE_STATE_REREAD_DELAY_SECS", 0)
    detail_reads: list[str] = []

    async def fake_run(*argv: str, **_kwargs: object):
        command = " ".join(argv)
        if command.endswith("merge_requests/42"):
            detail_reads.append(command)
            return {"iid": 42, "state": "opened", "detailed_merge_status": detailed}
        return []

    monkeypatch.setattr(source, "_run_json", fake_run)

    data = await source._fetch_gitlab(source.parse_source_url(MR_URL))

    # The panel's banner keys on mergeStateStatus == "blocked".
    assert data["mergeStateStatus"] == "blocked"
    # A settled answer is not re-read: one MR read, not three.
    assert len(detail_reads) == 1
