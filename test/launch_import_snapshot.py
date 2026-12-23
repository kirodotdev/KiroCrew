"""Synthetic account download shared by the launch tests."""

import json

from test_memory_cloud_sync_restore import OWNER, SOURCE, _jsonl  # noqa: F401
from test_memory_cloud_sync_restore_stores import _doc, _fact, _lesson

from kiro_crew.memory_cloud_sync import records

EPISODE_ID = "episode:4719f366-0677-11ef-9262-0242ac120002"
EPISODE_TEXT = "The synthetic billing job finished before midnight."


def _episode(label: str = "member:alice") -> dict:
    row = _fact(label)
    native = {"conversation_id": "conv-7", "session_key": "session:billing", "confidence": 0.6}
    proof = {"status": "active", "valid_from": "", "valid_until": ""}
    row.update(
        id=records.remote_id(label, EPISODE_ID, 0), title="", content=EPISODE_TEXT, scopes=[]
    )
    row["summary"] = EPISODE_TEXT
    row["metadata"] = {
        "crew.sync": "1",
        "crew.store": label,
        "crew.kind": "episode",
        "crew.id": EPISODE_ID,
        "crew.source": "extraction",
        "crew.session_key": "session:billing",
        "crew.tags": '["billing"]',
        "crew.importance": "0.7",
        "crew.episode": json.dumps(native),
        "crew.record_meta": json.dumps(proof),
        "crew.created_at": row["metadata"]["crew.created_at"],
        "crew.updated_at": row["metadata"]["crew.updated_at"],
    }
    return row


#: The same key in the Global store and in a private store, with different values.
ROWS = [
    _fact(),
    _fact("member:alice", raw='"Central time"'),
    _lesson("member:alice", "rule"),
    _lesson("global", "finding"),
    _fact("global", "pref.layout", '{"custom field" : [0, false, "café"]}'),
    _episode(),
    _doc("preferences"),
    _doc("history"),
]


class Remote:
    """The pinned sign-in's view of one account: a catalog, one snapshot, a final check."""

    def __init__(self, data: bytes, *, owner=OWNER, final=None, catalog=None) -> None:
        self.data, self.owner = data, owner
        self.final = owner if final is None else final
        self.listed = catalog if catalog is not None else {SOURCE: ("Old laptop", 1_800_000_000)}
        self.downloads = 0
        self.checks: list = []
        #: What the account answers for one registration instead of ``owner``: another
        #: owner's binding, or the error to raise. Keyed by instance id.
        self.registrations: dict = {}
        self.lookups: list = []

    async def catalog(self):
        return dict(self.listed)

    async def download(self, instance_id, write):
        self.downloads += 1
        await write(self.data)
        return self.owner

    async def registered_owner(self, instance_id):
        self.lookups.append(instance_id)
        answer = self.registrations.get(instance_id, self.owner)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def verify_unchanged(self, instance_id, version, *, record_revisions):
        self.checks.append((instance_id, version, dict(record_revisions)))
        if isinstance(self.final, Exception):
            raise self.final
        return self.final
