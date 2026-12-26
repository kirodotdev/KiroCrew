"""Shape checks for short LLM-generated labels: refusals, prose and verdicts.

Several paths ask a tool-free background turn for a short, user-visible label
(the dashboard session title, the Slack/Telegram conversation name, the nav
panel link chips, the session-list summary) and store the reply. A tool-free
turn cannot follow a URL, so a pasted link makes the model narrate the denial
("I cannot access external URLs …") instead of labeling, and prompt wording
alone cannot guarantee the shape of a generation. Every label path therefore
validates the reply with the SAME two checks before storing it:

- :func:`is_verdict_reply` -- the reply is a taught control word (``SKIP``,
  ``KEEP``), alone or followed by a reason, so it means "no label";
- :func:`looks_like_prose` -- the reply is a sentence about the task rather
  than a name, so it is discarded and the caller keeps its fallback.

Both session-naming paths also read the person's own text before they ask:

- :func:`is_small_talk` -- the text only greets, thanks or says goodbye, so it
  names no topic and the model could only answer ``SKIP``.

The disposition is the same everywhere: never persist the refusal, keep the
prior/fallback value. The checks were written for the dashboard title and
lived only there, so each new label path started from zero and stored the
sentence the guard exists to stop; this module is the single home so the paths
cannot drift again. The word and unspaced-character ceilings are parameters
because the prompts differ (a title is 3-6 words, a summary is up to 18).
"""

from __future__ import annotations

import re
import unicodedata

#: The fixed opening sentence of every session-naming prompt (the dashboard
#: title, its refresh, and the Slack/Telegram conversation name). The offline
#: fake backend (``kiro_crew.testing.fake_acp_backend``) recognises a naming
#: turn by this sentence and keeps a pinned copy of it.
NAMING_PROMPT_OPENING = "You are a session naming agent."

#: Punctuation an LLM wraps a title in, or ends it with, trimmed by both
#: session-title cleaners (the dashboard title and the channel conversation
#: name) and by the session summary, each through ``keep_paired_marks`` below,
#: which puts back a CJK mark whose partner is inside. The full-width and CJK quote forms matter because titles are
#: generated in the UI language: a zh/ja reply wraps in 「」 or “” and ends
#: with 。, none of which an ASCII-only strip removes, so the title would be
#: stored still quoted and a quoted SKIP would not read as the verdict.
TITLE_WRAP_CHARS = "\"'“”‘’「」『』《》.。．"

#: Ceiling on whitespace-separated words for a 3-6 word title. Anything
#: materially longer is the model answering instead of naming, so the ceiling
#: sits above any plausible real title and below a sentence.
TITLE_MAX_WORDS = 12

#: Codepoint ranges of scripts written WITHOUT spaces between words: kana, Han
#: (+ extension A and the compatibility block) and Thai. A label in one of them
#: is a single whitespace token, so the word ceiling can never fire for it --
#: it needs the character ceiling below instead. Hangul, Cyrillic, Devanagari,
#: Bengali and Latin are deliberately absent: those languages space their
#: words, so the word ceiling bounds a long sentence in them. A SHORT refusal
#: clears that ceiling, so it is caught by sentence shape instead -- see
#: ``ends_like_sentence`` and ``KO_SENTENCE_ENDINGS``.
_UNSPACED_SCRIPT_RANGES = (
    (0x0E00, 0x0E7F),  # Thai
    (0x3040, 0x30FF),  # Hiragana + Katakana
    (0x3400, 0x4DBF),  # CJK Unified Ideographs Extension A
    (0x4E00, 0x9FFF),  # CJK Unified Ideographs
    (0xF900, 0xFAFF),  # CJK Compatibility Ideographs
)

#: Ceiling on characters of unspaced script in a 3-6 word title. The title
#: prompt asks for ~4-14 characters in those languages, so this leaves headroom
#: for a long name while a refusal or an answer runs well past it. Counting
#: only the unspaced characters (not the whole string) keeps latin identifiers
#: free: "修复 PrivacyPanel 的动态键" spends 8 against the budget, not 24.
TITLE_MAX_UNSPACED_CHARS = 24

#: Sentence terminators that are NOT followed by a space in the scripts that use
#: them, so the ASCII rule's whitespace requirement would never fire on them.
_WIDE_TERMINATORS = "。！？"

#: Sentence terminators that ARE followed by a space, like the ASCII ones: the
#: Devanagari danda and double danda (Hindi, Bengali), the Arabic question mark,
#: the Urdu full stop, the Ethiopic full stop and question mark, the Armenian
#: full stop and the Myanmar section mark. Escapes keep the source ASCII.
_SPACED_TERMINATORS = ".!?\u0964\u0965\u061f\u06d4\u1362\u1367\u0589\u104b"

#: Every sentence terminator the end-of-reply rule reads, in any script: the
#: spaced ones above, the full-width/CJK ones and the halfwidth and full-width
#: full stops.
_SENTENCE_TERMINATORS = _SPACED_TERMINATORS + _WIDE_TERMINATORS + "\uff0e\uff61"

#: Commas in any script: ASCII, full-width, ideographic, Arabic, small and
#: halfwidth ideographic, Ethiopic.
_COMMAS = ",\uff0c\u3001\u060c\ufe50\uff64\u1363"

#: Closing quotes and brackets a model may wrap a sentence in. They are peeled
#: off before the last character is read, so a quoted sentence still ends in
#: its terminator.
_CLOSERS = "\"'\u201d\u2019\u300d\u300f\u300b\u00bb)\uff09"

#: A reply that ends in a terminator AND holds this many words reads as a
#: sentence. A 3-6 word title asked for "no punctuation" may still carry a
#: stray final period on a short name ("Fix login bug."), so three words stay
#: a name; four or more words closed by a terminator is a sentence.
SENTENCE_MIN_WORDS = 4

#: Openers that state a refusal in the first person ("I cannot access external
#: URLs"). A reply may open with one, or put one after an apology (see
#: ``_APOLOGY_OPENERS``).
_REFUSAL_OPENERS = (
    "i cannot",
    "i can not",
    "i can't",
    "i cant",
    "i am unable",
    "i'm unable",
    "i am not able",
    "i'm not able",
    "i do not have",
    "i don't have",
    "i dont have",
    "i was unable",
    "i will not",
    "i won't",
)

# Openers that mark the reply as prose about the model rather than a name, such
# as "I cannot access external URLs..." in answer to a pasted link.
PROSE_OPENERS = _REFUSAL_OPENERS + (
    "i need ",
    "i would need",
    "unable to",
    "cannot access",
    "can't access",
    "cannot fetch",
    "can't fetch",
    "sorry",
    "apologies",
    "unfortunately",
    "as an ai",
    "based solely",
    "based on the",
    "it seems",
    "it looks like",
    "here is",
    "here's",
    "here are",
    "the conversation",
    "this conversation",
    "note:",
)

#: The first-person apology a refusal opens with ("I'm sorry, but I can't open
#: that link"). Unlike a ``PROSE_OPENERS`` prefix it marks a refusal only when
#: one of ``_REFUSAL_OPENERS`` follows it, past any commas, sentence
#: terminators, dashes and spaces and a "but" ("I'm sorry I can't open links",
#: "My apologies, I cannot open that URL"). So a name that quotes the phrase is
#: left to the other signals, as on main ("I'm Sorry", "I'm Sorry I Haven't a
#: Clue", "I'm Sorry - Here's Why"), unless a refusal follows it that way ("I'm
#: Sorry But I Can't Help You"), which is refused, as a name that opens with
#: the refusal is. The typographic apostrophe reads as "'". Every path runs
#: the check, whatever ``openers`` it passes, since each path's openers already
#: refuse a reply that opens with one of ``_REFUSAL_OPENERS``.
_APOLOGY_OPENERS = (
    "i'm sorry",
    "im sorry",
    "i am sorry",
    "my apologies",
    "i apologize",
    "i apologise",
)

#: Korean refusal/prose shape. Hangul spaces its words, so the word ceiling
#: bounds a long Korean sentence -- but a refusal can be SHORT (about five
#: words), and ``PROSE_OPENERS`` is English-only, so a short Korean
#: refusal clears every other check. Korean is SOV: the verb that marks a
#: sentence as a sentence comes LAST, so prefix openers cannot catch it --
#: match the sentence-final conjugation instead. The polite declarative
#: endings close the sentence forms a labeling model actually emits: "-nida"
#: (U+B2C8 U+B2E4, the hamnida/seumnida/imnida family) and the informal-polite
#: "-eoyo"/"-ayo"/"-haeyo" (U+C5B4/U+C544/U+D574 + U+C694). A noun-phrase
#: label carries none of them; a plain-form (banmal) refusal stays a documented
#: false negative. The one useful prefix is "joesong" (U+C8C4 U+C1A1, "sorry"),
#: the apology opener. Both signals trade deliberately toward rejection: a
#: sentence-form Korean label ("the login does not work") loses to the
#: fallback, which is the cheaper failure -- a fallback is still the user's own
#: words, a refusal stored as the label is the bug. Escapes keep the source
#: ASCII; the runtime values are the Hangul strings.
KO_PROSE_OPENERS = ("\uc8c4\uc1a1",)
KO_SENTENCE_ENDINGS = (
    "\ub2c8\ub2e4",
    "\uc5b4\uc694",
    "\uc544\uc694",
    "\ud574\uc694",
)


def unspaced_script_chars(s: str) -> int:
    """Count characters belonging to a script written without word spaces."""
    return sum(1 for ch in s if any(lo <= ord(ch) <= hi for lo, hi in _UNSPACED_SCRIPT_RANGES))


def _opens_with_apology(lowered: str) -> bool:
    """True when *lowered* opens with an apology that a refusal follows."""
    lowered = lowered.replace("\u2019", "'")
    for apology in _APOLOGY_OPENERS:
        if lowered.startswith(apology):
            rest = lowered[len(apology) :].lstrip(
                _COMMAS + _SENTENCE_TERMINATORS + "-\u2013\u2014 "
            )
            if rest.startswith("but "):
                rest = rest[len("but ") :]
            return rest.startswith(_REFUSAL_OPENERS)
    return False


def ends_like_sentence(text: str) -> bool:
    """True when *text* ends in a sentence terminator of any script AND holds
    a comma of any script or at least ``SENTENCE_MIN_WORDS`` words.

    This is the language-neutral refusal shape. The label prompts ask for a
    name with no punctuation, and a name is a noun phrase, so it neither ends
    a sentence nor joins clauses. A refusal is a sentence in whatever language
    the model was told to write in ("No puedo acceder a ese enlace.",
    "मैं इस लिंक को नहीं खोल सकता।", "申し訳ありませんが、リンクを開けません。"):
    it closes with its script's terminator, and it is either a clause or
    several words long. Reading the shape instead of a phrase list covers every
    shipped language at once, with no per-locale vocabulary to keep up.

    A path that strips a trailing period before its other checks must call
    this on the reply line BEFORE that strip, or the terminator is gone.
    """
    stripped = text.strip().rstrip(_CLOSERS).rstrip()
    if not stripped or stripped[-1] not in _SENTENCE_TERMINATORS:
        return False
    body = stripped.rstrip(_SENTENCE_TERMINATORS)
    if any(char in _COMMAS for char in body):
        return True
    return len(body.split()) >= SENTENCE_MIN_WORDS


def looks_like_prose(
    text: str,
    *,
    max_words: int = TITLE_MAX_WORDS,
    max_unspaced_chars: int = TITLE_MAX_UNSPACED_CHARS,
    openers: tuple[str, ...] = PROSE_OPENERS,
    sentence_shape: bool = True,
) -> bool:
    """True when an LLM label reply is a sentence about the task, not a label.

    The labeling call is tool-free by contract (``run_bg_oneliner`` rejects
    every permission request), so a message containing a URL can make the model
    narrate the denial instead of labeling -- and that narration was being
    persisted as the label. Prompt wording alone cannot guarantee the shape of
    a generation, so the reply is also validated here and treated as SKIP when
    it fails, which routes to the caller's existing fallback.

    Five signals, each independently sufficient:

    - a refusal/narration opener (see ``PROSE_OPENERS``), or an apology that
      a refusal follows (see ``_APOLOGY_OPENERS``);
    - more words than the path's contract carries (``max_words``);
    - more unspaced-script characters than the contract carries
      (``max_unspaced_chars``). Chinese, Japanese and Thai put no spaces
      between words, so a whole sentence in them is ONE word by ``str.split``
      and slips past the word ceiling entirely;
    - sentence-terminating punctuation with text after it. A spaced terminator
      (ASCII, the danda, the Arabic question mark ...) must be followed by
      whitespace so "Node.js upgrade plan" and "Ship v1.2 to prod" stay valid;
      the full-width forms must not, because the scripts that use them do not
      space after punctuation. A reply that ENDS in a terminator of any script
      and holds a comma or ``SENTENCE_MIN_WORDS`` words is prose too (see
      :func:`ends_like_sentence`): the language-neutral refusal shape.
    - Korean sentence shape (see ``KO_SENTENCE_ENDINGS``). Hangul spaces its
      words, but a refusal is short enough to clear the word ceiling, and a
      prefix opener cannot catch an SOV language whose refusal verb comes last
      -- so the sentence-final polite conjugation is matched instead, a grammar
      fact rather than a phrase list.

    The two ceilings default to the 3-6 word title contract; a path whose
    prompt asks for a longer label (the 18-word session summary) passes its
    own so a legitimate long reply is not mistaken for prose. ``openers`` lets
    a path drop the entries that describe ITS legitimate output (a summary may
    well open with "the conversation"), and ``sentence_shape=False`` turns off
    the terminator and Korean-conjugation signals for a path whose label is a
    descriptive sentence by contract -- those two signals tell a name from a
    sentence, and cannot tell a summary from a refusal.

    Known false negative: a SHORT refusal in any language other than English
    or Korean that carries NO terminator ("无法访问该链接", "No puedo acceder a
    ese enlace") clears every signal and lands as the label. Without the
    terminator it has the same shape as a name, so only a per-locale phrase
    list could catch it, and keeping one per shipped locale is whack-a-mole.
    It fails to a wrong-but-short label, never to a paragraph.
    """
    stripped = text.strip()
    if not stripped:
        return False
    lowered = stripped.lower()
    if lowered.startswith(openers) or _opens_with_apology(lowered):
        return True
    if stripped.startswith(KO_PROSE_OPENERS):
        return True
    if len(stripped.split()) > max_words:
        return True
    if unspaced_script_chars(stripped) > max_unspaced_chars:
        return True
    if not sentence_shape:
        return False
    if stripped.endswith(KO_SENTENCE_ENDINGS):
        return True
    if ends_like_sentence(stripped):
        return True
    for index, char in enumerate(stripped[:-1]):
        if char in _SPACED_TERMINATORS and stripped[index + 1].isspace():
            return True
        if char in _WIDE_TERMINATORS:
            return True
    return False


#: Characters that read as a verdict-reason separator right after a control
#: word ("SKIP: too vague", "SKIP (too vague)"). Deliberately NOT every
#: non-alphanumeric: "-" and "." separate only when spaced away from the next
#: word, so identifier labels the prompt tells the model to keep verbatim
#: ("KEEP-ALIVE header bug", "SKIP.md parser fix") survive, and "_" never
#: separates ("SKIP_TESTS env var flag"). The full-width forms of these marks
#: and of ".", and the ideographic comma and full stop, separate with no space
#: after them ("SKIP：仅为问候"): the title prompts ask for the UI language, and
#: zh/ja text does not space after punctuation.
_VERDICT_TRAILERS = ":,;!?(\uff1a\uff0c\uff1b\uff01\uff1f\uff08\uff0e\u3001\u3002"

#: Dashes that separate like "-": when a space comes before or after the dash,
#: or nothing follows it ("SKIP — too vague"), while "SKIP—ALIVE flag" stays a
#: label. The en and em dash are what a model writes a reason after; the
#: horizontal bar is the form Japanese text often gives the em dash.
_VERDICT_DASHES = "-\u2013\u2014\u2015"

#: The zh/ja dash is two em dashes or horizontal bars with no space on either
#: side ("SKIP——仅为问候"), so a doubled one separates on its own.
_WIDE_DASHES = "\u2014\u2015"


def is_verdict_reply(text: str, control_words: tuple[str, ...]) -> bool:
    """True when *text* is a control word, alone or followed by a reason.

    The word is matched case-insensitively on every shape: the words are
    taught as literal ASCII, but a lowercased echo is still a verdict, with
    or without a reason attached ("skip", "Skip: greetings only", "keep - the
    title still fits"). What separates a verdict-plus-reason from a real
    label OPENING with the word is the separator: punctuation (or a spaced or
    doubled dash / spaced period) means verdict, while a plain following
    word or an identifier joiner means label ("SKIP and KEEP handling",
    "Keep alive timer bug", "SKIPPED frames in reveal", "KEEP-ALIVE header
    bug").
    """
    upper = text.upper()
    if upper in control_words:
        return True
    for word in control_words:
        if not upper.startswith(word):
            continue
        rest = text[len(word) :]
        head = rest.lstrip()
        spaced = len(head) != len(rest)
        if not head:
            return True
        char = head[0]
        if char in _VERDICT_TRAILERS:
            return True
        if char in _VERDICT_DASHES and (spaced or len(head) < 2 or head[1].isspace()):
            return True
        if char in _WIDE_DASHES and len(head) > 1 and head[1] in _WIDE_DASHES:
            return True
        if char == "." and (len(head) < 2 or head[1].isspace()):
            return True
    return False


#: What a text may carry beside small talk and still be small talk: a Slack mention, which
#: leads a channel message to the bot (``<@U0123>``), and an emoji code (``:wave:``).
_SMALL_TALK_NOISE_RE = re.compile(r"<[@!][^<>]{1,100}>|:[a-z0-9_+-]{1,50}:")

#: Dropped inside a word, so "how's" and "how\u2019s" both read "hows". The variation
#: selector after an emoji is a mark, so left in it would read as a word of its own.
#: ``casefold`` leaves the dot of a Turkish capital I (\u0130yi) as a mark behind the i.
_SMALL_TALK_DROPPED = str.maketrans("", "", "'\u2019\ufe0f\u0307")


def _small_talk_words(text: str) -> list[str]:
    """The words of *text*, casefolded, split on everything but letters, marks and digits."""
    plain = _SMALL_TALK_NOISE_RE.sub(" ", unicodedata.normalize("NFC", text).casefold())
    kept = plain.translate(_SMALL_TALK_DROPPED)
    return "".join(ch if unicodedata.category(ch)[0] in "LMN" else " " for ch in kept).split()


#: Phrases that greet, thank, check that someone is there, ask to wait or say goodbye,
#: one entry per shipped UI language. A phrase missing here costs one naming call. A
#: phrase that can ask for work would cost the chat its name, so "yes", "ok", "help" and
#: "continue" stay out: the reply to one of them may be what the chat is about.
_SMALL_TALK = frozenset(
    " ".join(_small_talk_words(phrase))
    for language in (
        "hi|hello|hey|hiya|howdy|yo|sup|greetings|morning|good morning|good afternoon"
        "|good evening|good day|good night|how are you|how are you doing|how is it going"
        "|how's it going|what's up|are you there|you there|anyone there|still there"
        "|are you around|thanks|thank you|thanks a lot|many thanks|thx|ty|cheers|one sec"
        "|one second|one moment|just a sec|just a second|just a moment|hold on|brb|bye"
        "|goodbye|see you|see you later|talk later|lol|haha|hmm",
        "你好|您好|你好啊|你好吗|大家好|嗨|哈喽|早|早安|早上好|上午好|中午好|下午好|晚上好|晚安|在吗"
        "|在么|在不在|你在吗|有人吗|谢谢|谢谢你|谢谢您|多谢|感谢|稍等|等一下|再见|拜拜|哈哈|謝謝|在嗎",
        "नमस्ते|नमस्कार|हैलो|सुप्रभात|कैसे हो|आप कैसे हैं|धन्यवाद|शुक्रिया|अलविदा",
        "hola|buenas|buenos días|buenos dias|buenas tardes|buenas noches|qué tal|que tal"
        "|cómo estás|como estas|gracias|muchas gracias|adiós|adios|hasta luego",
        "bonjour|bonsoir|salut|coucou|ça va|comment ça va|merci|merci beaucoup|bonne nuit"
        "|au revoir",
        "নমস্কার|হ্যালো|সুপ্রভাত|কেমন আছেন|আপনি কেমন আছেন|কেমন আছো|ধন্যবাদ",
        "olá|ola|oi|bom dia|boa tarde|boa noite|tudo bem|obrigado|obrigada|muito obrigado"
        "|muito obrigada|tchau",
        "привет|здравствуйте|здравствуй|доброе утро|добрый день|добрый вечер|как дела"
        "|спасибо|большое спасибо|пока|до свидания",
        "hallo|moin|servus|guten morgen|guten tag|guten abend|gute nacht|wie geht's|danke"
        "|danke schön|vielen dank|tschüss",
        "こんにちは|こんばんは|おはよう|おはようございます|もしもし|やあ|どうも|ありがとう|ありがとうございます"
        "|お疲れ様です|おやすみ|さようなら|またね",
        "merhaba|selam|günaydın|iyi günler|iyi akşamlar|iyi geceler|nasılsın|teşekkürler"
        "|teşekkür ederim|sağ ol|sağol|görüşürüz",
        "안녕|안녕하세요|여보세요|고마워|고마워요|고맙습니다|감사합니다|잠시만요",
        "ciao|salve|buongiorno|buonasera|buonanotte|come stai|come va|grazie|grazie mille"
        "|arrivederci",
    )
    for phrase in language.split("|")
)
_SMALL_TALK_PHRASE_WORDS = max(len(phrase.split()) for phrase in _SMALL_TALK)

#: Words that may stand beside small talk ("ok thanks", "hi team"). Alone they are not
#: small talk: "ok" and "great" also accept an offer, and the reply then does the work.
_SMALL_TALK_FILLERS = frozenset(
    "ok okay cool great nice good perfect awesome well oh so and very much again there all"
    " everyone team guys folks today bot crew kiro".split()  # wokeignore:rule=guys
)

#: Longest text read as small talk. A longer one says something, whatever its words.
_SMALL_TALK_MAX_CHARS = 200


def is_small_talk(text: str) -> bool:
    """Whether *text* only greets, thanks, checks that someone is there or says goodbye.

    Every word must belong to a phrase of ``_SMALL_TALK`` or be a filler beside one. A
    path, a link, a slash command, an error name, a number or a word in no list
    therefore answers False, and the caller asks the model. The list decides and not
    the length: two Chinese characters are a greeting (你好) or a topic (登录, "sign in").
    """
    if len(text) > _SMALL_TALK_MAX_CHARS or "/" in text:
        return False
    words = _small_talk_words(text)
    found = False
    while words:
        for size in range(_SMALL_TALK_PHRASE_WORDS, 0, -1):
            if " ".join(words[:size]) in _SMALL_TALK:
                found, words = True, words[size:]
                break
        else:
            if words[0] not in _SMALL_TALK_FILLERS:
                return False
            words = words[1:]
    return found


_PAIRED_MARKS = {"《": "》", "「": "」", "『": "』"}
_PAIRED_CLOSERS = {closer: opener for opener, closer in _PAIRED_MARKS.items()}


def keep_paired_marks(line: str, title: str) -> str:
    """*title* (*line* with its wrap marks trimmed) with each trimmed mark whose partner is inside put back.

    Trimming ``TITLE_WRAP_CHARS`` from both ends takes each mark on its own, so it
    also took one half of a 《》, 「」 or 『』 pair the label holds as part of its
    name: "《三体》读后感" and "《三体》与《球状闪电》" name a work, they are not
    wrapped in one. A pair that wraps the whole label is still trimmed
    ("《三体》" -> "三体"). Curly and ASCII quotes keep the plain trim
    (test_label_apology_refusal.py). Every cleaner that trims the set puts the
    marks back through here: the dashboard title, the channel conversation name
    and the session summary.
    """
    if not title:
        return title
    lo = line.find(title)
    hi = lo + len(title)
    # Widen [lo, hi) over each trimmed mark, innermost first, while its partner
    # is inside: an outer mark's partner may be one just put back. A stop or quote
    # trimmed between them comes back with the mark ("映画『君の名は。』").
    while True:
        i = lo - 1
        while i >= 0 and _unpaired_trim(line[i]):
            i -= 1
        if i < 0 or line[i] not in _PAIRED_MARKS or not lo <= _partner(line, i) < hi:
            break
        lo = i
    while True:
        j = hi
        while j < len(line) and _unpaired_trim(line[j]):
            j += 1
        if j == len(line) or line[j] not in _PAIRED_CLOSERS or not lo <= _partner(line, j) < hi:
            break
        hi = j + 1
    return line[lo:hi]


def without_outer_marks(label: str) -> str:
    """*label* as the refusal and verdict checks read it, without the marks at its ends.

    :func:`keep_paired_marks` can put an opening mark back at the start of the label.
    A check of how the label begins would then miss it: "「I cannot access that link」
    -- no browser" begins with "I cannot".
    """
    return label.strip(TITLE_WRAP_CHARS + " \t\r")


def _unpaired_trim(char: str) -> bool:
    """Whether the trim takes *char* and it has no partner to look for."""
    if char in _PAIRED_MARKS or char in _PAIRED_CLOSERS:
        return False
    return char.isspace() or char in TITLE_WRAP_CHARS


def _partner(line: str, at: int) -> int:
    """Index of the mark that pairs with the paired mark at *at*, by nesting depth; -1 if none."""
    mark = line[at]
    if mark in _PAIRED_MARKS:
        partner, indexes = _PAIRED_MARKS[mark], range(at + 1, len(line))
    else:
        partner, indexes = _PAIRED_CLOSERS[mark], range(at - 1, -1, -1)
    depth = 0
    for k in indexes:
        if line[k] == mark:
            depth += 1
        elif line[k] == partner:
            if depth == 0:
                return k
            depth -= 1
    return -1
