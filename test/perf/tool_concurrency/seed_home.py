"""Fill the bench gateway's home before it starts. Run by ``bench.py`` as a child.

``KIROCREW_HOME`` names the home. Arguments: member id, store name, index mode, and
how many chat sessions and messages each to write into the chat history. The member
and its store are declared through the product's own config save; the chat history
is written through ``ConversationLog``, with message text taken from the store's own
episodes so searches meet text of real length and vocabulary.
"""

from __future__ import annotations

import random
import sqlite3
import sys
from pathlib import Path

from kiro_crew.config.loader import KiroCrewConfig, config_dir
from kiro_crew.config.loader_config import KiroCrewAgentConfig
from kiro_crew.config.memory_sections import MemoryStoreConfig
from kiro_crew.history import ConversationLog
from kiro_crew.history_archive_text import RECORD_DIR
from kiro_crew.history_files import ARCHIVE_DIR_NAME


def main() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # test/, for a bare child
    from real_data_home import refuse_real_home

    refuse_real_home()
    member, store, index_mode = sys.argv[1:4]
    sessions, messages = int(sys.argv[4]), int(sys.argv[5])
    keys = [f"chat-{90000 + number}-1796000000" for number in range(sessions)]
    if keys and messages > 0:
        transcripts = Path(config_dir()) / "sessions"  # where ConversationLog writes
        archive = transcripts / ARCHIVE_DIR_NAME  # where it moves the rows of a long transcript
        # A dot folder holds what it keeps beside every transcript, such as message counts.
        names = (".*", *(f"{key}.*" for key in keys))
        found = (path for name in names for path in transcripts.glob(name))
        refuse_real_home(transcripts, archive, archive / RECORD_DIR, *found)
    cfg = KiroCrewConfig.load()
    cfg.memory_stores[store] = MemoryStoreConfig(
        owner_member_id=member, owner_member=member, memory_version=2
    )
    cfg.agents[member] = KiroCrewAgentConfig(member_id=member, memory_store=store)
    cfg.memory.embedding_provider = "llama_cpp"
    cfg.memory.index.mode = index_mode
    cfg.save()

    db = Path(config_dir()) / "memory_stores" / store / "memory.db"
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
        texts = [
            row[0]
            for row in conn.execute(
                "SELECT text FROM memory_items WHERE kind = 'episode' AND text != '' LIMIT 20000"
            )
        ]
    rng = random.Random(7)
    log = ConversationLog()
    for key in keys:
        for turn in range(messages):
            role = "user" if turn % 2 == 0 else "assistant"
            log.append(key, role, rng.choice(texts) if texts else f"message {turn}")
    print(f"seeded {sessions} sessions x {messages} messages", flush=True)


if __name__ == "__main__":
    main()
