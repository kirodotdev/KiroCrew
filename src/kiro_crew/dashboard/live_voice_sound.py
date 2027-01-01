"""The microphone's sound in a live conversation: what is kept of it, and how loud it is."""

from __future__ import annotations

from array import array
from collections import deque
from itertools import takewhile

#: What is played again before a sentence's first sound: the start is told late.
PRE_ROLL_SECS = 1.5
#: The longest sentence that is kept for that, far above what is said with no pause that ends it.
MAX_KEPT_SECS = 300.0
#: What stays of the sound when a sentence is whole: the next one can have begun.
AFTER_SENTENCE_SECS = 0.5
BYTES_A_SEC = 32_000
#: How far back the microphone's loudness is known, and what is still however soft they speak.
PEAKS_SECS, STILL_PEAK = 10.0, 200
#: A tenth of a second of it, for the model when the page sends nothing.
QUIET = bytes(BYTES_A_SEC // 10)


def loudness(pcm: bytes) -> float:
    """How far *pcm* is from silence, on the average."""
    samples = memoryview(pcm).cast("h")
    return sum(map(abs, samples)) / len(samples)


class Microphone:
    """The sound of the sentence under way, and a little before it."""

    def __init__(self) -> None:
        self._parts: "deque[bytes]" = deque()
        self._size = 0
        #: A sentence is under way: nothing of it is let go.
        self.holds = False
        #: It is longer than what is kept: its start is known by its words alone.
        self.cut = False
        #: How long each piece of late was, and its loudest sample.
        self._peaks: "deque[tuple[float, int]]" = deque()

    def add(self, pcm: bytes) -> None:
        if pcm:
            self._parts.append(pcm)
            self._size += len(pcm)
            samples = array("h", pcm[: len(pcm) // 2 * 2]) or array("h", (0,))
            self._peaks.append((len(pcm) / BYTES_A_SEC, max(max(samples), -min(samples))))
            while sum(secs for secs, _peak in self._peaks) > PEAKS_SECS:
                self._peaks.popleft()
            if pcm is QUIET:  # nothing came from the page, so how still it is there is not known
                self._peaks.clear()
        limit = int((MAX_KEPT_SECS if self.holds else PRE_ROLL_SECS) * BYTES_A_SEC)
        self.cut = self.holds and (self.cut or self._size > limit)
        while (over := self._size - limit) > 0:
            first = self._parts.popleft()
            self._size -= len(first)
            if len(first) > over:  # its newest part still has its place
                self._parts.appendleft(first[over:])
                self._size += len(first) - over

    def still_for(self) -> float:
        """How many seconds it has been still by now, beside the loudest it heard of late."""
        limit = max(STILL_PEAK, max((peak for _secs, peak in self._peaks), default=0) // 8)
        return sum(
            secs for secs, _ in takewhile(lambda one: one[1] <= limit, reversed(self._peaks))
        )

    def sentence_is_whole(self, keep: float = AFTER_SENTENCE_SECS) -> None:
        """Let go of it, but for its last moment."""
        self.holds = False
        while self._parts and self._size - len(self._parts[0]) >= keep * BYTES_A_SEC:
            self._size -= len(self._parts.popleft())

    def parts(self, *, whole: bool) -> "list[bytes]":
        """All that is kept, or only its last moment."""
        last: "deque[bytes]" = deque()
        size = 0
        for pcm in reversed(self._parts):
            size += len(pcm)
            if not whole and size > PRE_ROLL_SECS * BYTES_A_SEC:
                break
            last.appendleft(pcm)
        return list(last)


__all__ = ["BYTES_A_SEC", "Microphone", "PRE_ROLL_SECS", "QUIET", "loudness"]
