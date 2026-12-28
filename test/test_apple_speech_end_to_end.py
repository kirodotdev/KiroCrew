"""One real run of the ``apple`` STT provider on a Mac: the compiled helper transcribes speech
that ``say`` makes, from a file and while it is still being spoken. Its other tests are in
``test_apple_speech.py``.
"""

from __future__ import annotations

import asyncio
import shutil
import sys
import wave

import pytest

from kiro_crew import apple_speech
from kiro_crew.testing.wait import await_until

_PREFERRED_SAY_VOICE = "Samantha"


def _en_us_say_voice(listing: str) -> str | None:
    """Pick an installed en_US voice from ``say -v '?'`` output.

    Each line reads ``<name>  <locale>  # <sample>``. A name can hold spaces and
    parentheses, so the locale is the last field before the ``#``. Samantha wins
    when present; otherwise the first en_US voice listed is used.
    """
    voices = []
    for line in listing.splitlines():
        fields = line.split("#", 1)[0].split()
        if len(fields) >= 2 and fields[-1] == "en_US":
            voices.append(" ".join(fields[:-1]))
    if _PREFERRED_SAY_VOICE in voices:
        return _PREFERRED_SAY_VOICE
    return voices[0] if voices else None


async def _say_voice_args() -> list[str]:
    """``say`` flags that pin an installed en_US voice, or none at all.

    With no en_US voice installed the fixture uses the host's default voice.
    """
    proc = await asyncio.create_subprocess_exec("say", "-v", "?", stdout=asyncio.subprocess.PIPE)
    out, _ = await proc.communicate()
    voice = _en_us_say_voice(out.decode("utf-8", "replace"))
    return ["-v", voice] if voice else []


class TestEnUsSayVoice:
    """The e2e fixtures synthesize English, so the voice must speak en_US.

    The host's default voice can be non-English or mis-speak the phrase, while
    the recognizer is pinned to en-US.
    """

    LISTING = (
        "Albert              en_US    # Hello! My name is Albert.\n"
        "Anna                de_DE    # Hallo! Ich heiße Anna.\n"
        "Eddy (English (US)) en_US    # Hello! My name is Eddy.\n"
        "Samantha            en_US    # Hello! My name is Samantha.\n"
    )

    def test_prefers_samantha(self):
        assert _en_us_say_voice(self.LISTING) == "Samantha"

    def test_falls_back_to_first_en_us_voice(self):
        listing = self.LISTING.replace("Samantha ", "Zoe      ")
        assert _en_us_say_voice(listing) == "Albert"

    def test_keeps_a_name_with_spaces(self):
        listing = "Anna   de_DE  # Hallo\nEddy (English (US)) en_US # Hi\n"
        assert _en_us_say_voice(listing) == "Eddy (English (US))"

    def test_none_when_no_en_us_voice(self):
        listing = "Anna   de_DE  # Hallo\nDaniel en_GB # Hello\n"
        assert _en_us_say_voice(listing) is None
        assert _en_us_say_voice("") is None


@pytest.mark.skipif(
    sys.platform != "darwin",
    reason="Apple on-device speech is macOS-only",
)
class TestEndToEndMacOS:
    """One real run: build the helper, synthesize speech, transcribe it.

    Skipped rather than mocked on other platforms because the point is to catch a
    Swift-side regression (an API rename, a signature change) that no mock can see.
    """

    @pytest.mark.asyncio
    async def test_round_trip(self, tmp_path):
        if apple_speech._macos_major() < apple_speech.MIN_MACOS_MAJOR:
            pytest.skip("host macOS predates the SpeechAnalyzer API")
        if apple_speech._swiftc() is None:
            pytest.skip("no Swift toolchain on this host")
        if not shutil.which("say"):
            pytest.skip("no `say` to synthesize a fixture")
        voice_args = await _say_voice_args()

        audio = tmp_path / "sample.aiff"
        # ``-v`` pins an en_US voice, when one is installed, to match the en-US
        # recognizer below.
        # ``-o`` makes ``say`` write the AIFF instead of playing it through the
        # sound output, so the fixture is silent on the developer's machine. The
        # child runs from tmp_path so any file it creates lands there, not in
        # the checkout it would otherwise inherit as CWD.
        proc = await asyncio.create_subprocess_exec(
            "say", *voice_args, "-o", str(audio), "the build is green", cwd=tmp_path
        )
        await proc.wait()
        assert audio.is_file()

        text, meta = await apple_speech.transcribe(str(audio), locale="en-US")
        assert text, f"no transcript: {meta}"
        assert "green" in text.lower()
        assert meta["transcribe_secs"] > 0

    @pytest.mark.asyncio
    async def test_streaming_emits_partials_before_the_audio_ends(self, tmp_path):
        """The whole point of the live path: text must appear WHILE the user speaks.

        Audio is fed at the pace of speech, and a partial must arrive while the stream is
        still open. A busy host recognizes slower than a person speaks, so the microphone
        stays on: silence follows the sentence until the test has seen the partial. A
        batching implementation (which is what SpeechTranscriber does even with
        `.fastResults`) answers only once the stream is finished, so it fails here.
        """
        if apple_speech._macos_major() < apple_speech.MIN_MACOS_MAJOR:
            pytest.skip("host macOS predates the SpeechAnalyzer API")
        if apple_speech._swiftc() is None:
            pytest.skip("no Swift toolchain on this host")
        for tool in ("say", "afconvert"):
            if not shutil.which(tool):
                pytest.skip(f"no `{tool}` to build a 16 kHz fixture")
        voice_args = await _say_voice_args()

        aiff = tmp_path / "s.aiff"
        # ``-o`` writes the AIFF instead of playing it; cwd=tmp_path keeps any
        # stray output out of the checkout (see test_round_trip).
        proc = await asyncio.create_subprocess_exec(
            "say",
            *voice_args,
            "-o",
            str(aiff),
            "the continuous integration build is green and the tests all pass",
            cwd=tmp_path,
        )
        await proc.wait()
        wav = tmp_path / "s.wav"
        # LEI16 @ 16 kHz mono — the format the dashboard's audio worklet produces.
        proc = await asyncio.create_subprocess_exec(
            "afconvert",
            str(aiff),
            str(wav),
            "-f",
            "WAVE",
            "-d",
            "LEI16@16000",
            "-c",
            "1",
            cwd=tmp_path,
        )
        await proc.wait()
        if not wav.is_file():
            pytest.skip("afconvert did not produce a fixture")

        with wave.open(str(wav), "rb") as w:
            pcm = w.readframes(w.getnframes())
        assert len(pcm) > 32000, "fixture too short to test liveness"

        session = apple_speech.StreamingSession(locale="en-US")
        problem = await session.start()
        if problem:
            pytest.skip(f"streaming helper unavailable: {problem}")

        first_partial = asyncio.Event()
        sentence_fed = asyncio.Event()

        async def consume() -> None:
            async for event in session.events():
                if event.get("type") == "partial":
                    first_partial.set()

        async def speak() -> None:
            chunk = 3200  # 100 ms
            for offset in range(0, len(pcm), chunk):
                await session.feed(pcm[offset : offset + chunk])
                await asyncio.sleep(chunk / 32000)
            sentence_fed.set()
            while True:
                await session.feed(bytes(chunk))
                await asyncio.sleep(chunk / 32000)

        reader = asyncio.create_task(consume())
        microphone = asyncio.create_task(speak())
        try:
            await await_until(first_partial, what="a partial result while the stream is open")
            await await_until(sentence_fed, what="the end of the sentence")
            microphone.cancel()
            text = await session.finish()
            await await_until(reader, what="partial-result reader")
        finally:
            microphone.cancel()
            await session.close()

        assert "green" in text.lower(), text
