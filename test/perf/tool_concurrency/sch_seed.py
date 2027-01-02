"""Probe step 2 (never merged): write made-up chats into the bench gateway's home.

Run by ``sch_probe.py`` as a child, before the gateway starts, with ``KIROCREW_HOME``
naming the home. Two kinds, either or both:

* ``--old N``: N chats of 40 messages, written straight to their transcript files in
  the format ``ConversationLog.append`` writes (a metadata line, then one
  ``{"role", "content", "ts"}`` line per message), with mtimes a day and more in the
  past, so every one is older than the index's quiet window at gateway start. Much
  faster than 40 appends each (5,000 chats would take about 10 minutes that way).
  Message text comes from the store's own episodes, as ``seed_home.py`` does.
* ``--big N --big-mb M``: N chats of about M MB each, written through
  ``ConversationLog.append`` (so a chat past 10 MB rotates into the archive the way a
  real one does), of made-up text that holds the words of every bench question. Their
  mtimes are then set ``--future-secs`` ahead, so they stay inside the index's quiet
  window (``_INDEX_QUIET_WINDOW_SECS``) for the whole run without being written again:
  the index never takes them, and their file identity never changes, so a fold kept
  by one call is still valid for the next.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sqlite3
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from bench import CONTEXTS, QUERIES  # noqa: E402

#: The words the made-up big chats are drawn from: every word of every bench question,
#: so each question's words occur in each big chat, plus common filler.
_FILLER = (
    "the a of to and in it we should check then after before because this that with "
    "for on is was are be not but our your can will would could please thanks ok yes"
).split()
_WORDS = sorted({w for phrase in (*QUERIES, *CONTEXTS) for w in phrase.split()}) + _FILLER

OLD_PREFIX = "chat-9"  # chat-90000-... like seed_home.py
BIG_PREFIX = "chat-8"  # chat-80000-...: never a seed_home.py key


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).isoformat()


def _episodes(store_db: Path) -> list[str]:
    with sqlite3.connect(f"file:{store_db}?mode=ro", uri=True) as conn:
        return [
            row[0]
            for row in conn.execute(
                "SELECT text FROM memory_items WHERE kind = 'episode' AND text != '' LIMIT 20000"
            )
        ]


def write_old(sessions: Path, count: int, texts: list[str], messages: int = 40) -> None:
    rng = random.Random(7)
    base = time.time() - 86400
    sessions.mkdir(parents=True, exist_ok=True)
    for number in range(count):
        key = f"chat-{90000 + number}-1796000000"
        stamp = base - (count - number) * 60  # newest last, one minute apart
        lines = [{"_type": "metadata", "created_at": _iso(stamp), "last_consolidated": 0}]
        for turn in range(messages):
            lines.append(
                {
                    "role": "user" if turn % 2 == 0 else "assistant",
                    "content": rng.choice(texts) if texts else f"message {turn}",
                    "ts": _iso(stamp + turn),
                }
            )
        path = sessions / f"{key}.jsonl"
        path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
        os.utime(path, (stamp + messages, stamp + messages))


def write_big(count: int, megabytes: float, future_secs: float) -> list[str]:
    from kiro_crew.history import ConversationLog

    rng = random.Random(11)
    log = ConversationLog()
    keys = [f"chat-{80000 + number}-1796000000" for number in range(count)]
    target = int(megabytes * 1024 * 1024)
    for key in keys:
        written, turn = 0, 0
        while written < target:
            # About 8 KB of text per message, as a long agent reply is.
            text = " ".join(rng.choice(_WORDS) for _ in range(1400))
            log.append(key, "user" if turn % 2 == 0 else "assistant", text)
            written += len(text) + 80
            turn += 1
    # Inside the quiet window for the whole run: mtime ahead of now. The archive
    # segments a rotation wrote keep their own times; only the live file is stamped.
    stamp = time.time() + future_secs
    for key in keys:
        path = log._path(key)
        os.utime(path, (stamp, stamp))
    return keys


def main() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # test/, for a bare child
    from real_data_home import refuse_real_home

    from kiro_crew.config.loader import config_dir

    refuse_real_home()
    parser = argparse.ArgumentParser()
    parser.add_argument("--store", required=True, help="the store name, for its episodes")
    parser.add_argument("--old", type=int, default=0)
    parser.add_argument("--big", type=int, default=0)
    parser.add_argument("--big-mb", type=float, default=1.0)
    parser.add_argument("--future-secs", type=float, default=4 * 3600)
    args = parser.parse_args()
    home = Path(config_dir())
    sessions = home / "sessions"
    refuse_real_home(sessions)
    started = time.monotonic()
    if args.old:
        texts = _episodes(home / "memory_stores" / args.store / "memory.db")
        write_old(sessions, args.old, texts)
    big = write_big(args.big, args.big_mb, args.future_secs) if args.big else []
    sizes = sum(p.stat().st_size for p in sessions.rglob("chat-8*") if p.is_file())
    print(
        json.dumps(
            {
                "seeded_old": args.old,
                "seeded_big": len(big),
                "big_mb": args.big_mb,
                "big_bytes_on_disk": sizes,
                "secs": round(time.monotonic() - started, 1),
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
