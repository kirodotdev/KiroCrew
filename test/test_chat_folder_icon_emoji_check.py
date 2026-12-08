"""The folder emoji check takes every single RGI emoji, not only the ones whose
code points Unicode files as "symbol, other".

``_is_single_emoji`` is the one check behind a person's icon (PATCH and create),
a Bot's ``chat_folder_update(icon=...)``, the background generator's reply and a
folder archive import. Keycaps (1\ufe0f\u20e3, #\ufe0f\u20e3) and a dozen BMP
emoji whose base is punctuation, a letter or a math symbol (\u2139, \u203c,
\u2194, \u25fd ...) are single emoji and pass it. The PATCH route's side is in
test_chat_folder_icons.py. Tag-sequence flags are out of scope: they carry
invisible tag characters, a hidden-Unicode question, not this check's.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import kiro_crew.dashboard.chat_folders as chat_folders
import kiro_crew.dashboard.chat_folders_icons as icons

#: Single RGI emoji (Unicode emoji-test "fully-qualified", or default-emoji
#: presentation for ◽ ◾) whose base is outside "symbol, other".
SINGLE_EMOJI = [
    *(k + "\ufe0f\u20e3" for k in "0123456789#*"),  # keycaps
    "\u203c\ufe0f",  # ‼️
    "\u2049\ufe0f",  # ⁉️
    "\u2139\ufe0f",  # ℹ️
    "\u2194\ufe0f",  # ↔️
    "\u25fb\ufe0f",  # ◻️
    "\u25fc\ufe0f",  # ◼️
    "\u25fd",  # ◽
    "\u25fe",  # ◾
    "\u2934\ufe0f",  # ⤴️
    "\u2935\ufe0f",  # ⤵️
    "\u3030\ufe0f",  # 〰️
    "\u303d\ufe0f",  # 〽️
]

#: Still not one emoji: bare digits and keycap parts, two keycaps, a tag run
#: with no terminator or no flag base, a lone keycap mark.
NOT_ONE_EMOJI = [
    "1",
    "#",
    "1\ufe0f",
    "\u20e3",
    "1\u20e31\u20e3",
    "1\ufe0f\u20e32\ufe0f\u20e3",
    "\U0001f3f4\U000e0067\U000e0062",
    "\U000e0067\U000e0062\U000e007f",
    "\U0001f680\U000e0067\U000e007f",
    "\u2139\ufe0f\u2139\ufe0f",
    "\U0001f600\u200d1",
    "\U0001f600\u200d\u20e3",
    "abc",
    "🧪🚀",
]


def test_every_single_rgi_emoji_counts_as_one() -> None:
    refused = [e for e in SINGLE_EMOJI if not icons._is_single_emoji(e)]
    assert refused == [], f"{len(refused)} of {len(SINGLE_EMOJI)} single emoji refused"


def test_non_emoji_and_two_emoji_stay_refused() -> None:
    accepted = [s for s in NOT_ONE_EMOJI if icons._is_single_emoji(s)]
    assert accepted == []


@pytest.mark.asyncio
async def test_the_generator_keeps_a_keycap_reply() -> None:
    """A model that answers 1️⃣ for "Phase 1" gave an icon, not a failure."""
    state = MagicMock()
    with patch.object(chat_folders, "run_bg_oneliner", AsyncMock(return_value="1\ufe0f\u20e3\n")):
        icon = await chat_folders.generate_emoji_for_name(state, "Phase 1")
    assert icon == "1\ufe0f\u20e3"
