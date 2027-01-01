"""Which approval card a spoken yes may answer, and the one sentence that reads it out.

A card is read out only when all of it fits a short sentence that this module writes from the
card's own fields; the page's reader speaks it, never the model. What it can not say so stays for a
click: a command it does not know whole, one that installs, deletes, sends, pays, pushes or
publishes, one whose effect a configuration can change, and every card with a rule of its own (a
denied command, a held cloud command, a first use of AWS). The voice model writes none of it and
answers none of it: ``live_voice`` takes the yes from the person's own words (:func:`verdict`).
"""

from __future__ import annotations

import json
import os
import shlex
import stat
import unicodedata
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import Any, Final, Iterable, Mapping

from kiro_crew.config.paths import at_or_under, kiro_state_roots, peek_data_home
from kiro_crew.dashboard import always_allow_tool, grant_answers
from kiro_crew.dashboard.deferred_approvals import open_card_rows
from kiro_crew.dashboard.state import parse_cls_meta
from kiro_crew.hooks import validate_file_path
from kiro_crew.memory import MEMORY_DIR_NAME, WORKSPACE_DIR_NAME
from kiro_crew.steering_plan import may_load
from kiro_crew.trust_patterns import PATH_TRUST_KEY_PREFIX, path_trust_unresolved

YES, NO = "yes", "no"

#: The marks of an ordinary card. One with any other mark has a rule or a text of its own: a denied
#: command, a held cloud command, a first use of AWS, an organisation's rule, a yes for the whole
#: session, a sub-agent that asks. A mark that is new one day needs a click until it stands here.
_ORDINARY_MARKS: Final = frozenset(
    "approval_id request_id tool_call_id own_call own_project own_text outlives_turn tool_purpose "
    "tool_input tool_title "
    "tool_kind tool_name mcp_server is_shell is_read_only full_command trust_command_key "
    "trust_command_grantable trust_grantable base_command trust_base_grantable "
    "rejection_reason_accepted".split()
).union(
    (
        always_allow_tool.FIELD_GRANTABLE,
        always_allow_tool.FIELD_REF,
        always_allow_tool.FIELD_REFUSAL,
    ),
    (grant_answers.YOLO_ANSWERS_META_KEY, grant_answers.TRUST_ANSWERS_META_KEY),
    (grant_answers.CARD_TURN_META_KEY,),
)
#: With one of these a line is more than one plain command.
_JOINS: Final = frozenset(">|&;$`<(){}*?~\\")
#: The whole names a project's own script may have: only its name is known, so it has to be one that
#: everybody uses for the same thing.
_SCRIPTS: Final = frozenset(
    "test tests build compile lint typecheck type-check format:check".split()
)
_TESTS, _BUILD = ("run the tests", "跑测试"), ("build the project", "构建项目")
#: How a command starts, what it does, and the options that change nothing of that. After them only
#: the name of one file or folder may stand, and nothing where the last is false. A command that is
#: not here, or has a word that nothing here accounts for, needs a click. Each of these runs the
#: project's own code, and the sentence names it. None is here whose settings can add an effect that the sentence
#: leaves out: ``git fetch`` can delete tags, ``ruff check`` can write files, ``git commit`` can run
#: any hook.
_KNOWN: "Final[tuple[tuple[tuple[str, ...], tuple[str, str], tuple[str, ...], bool], ...]]" = (
    (("pytest",), _TESTS, ("-q", "-v", "-x", "-s", "-vv"), True),
    (("python", "-m", "pytest"), _TESTS, ("-q", "-v", "-x", "-s", "-vv"), True),
    (("python3", "-m", "pytest"), _TESTS, ("-q", "-v", "-x", "-s", "-vv"), True),
    (("npm", "test"), _TESTS, (), False),
    (("pnpm", "test"), _TESTS, (), False),
    (("yarn", "test"), _TESTS, (), False),
    (("cargo", "test"), _TESTS, (), False),
    (("go", "test"), _TESTS, ("-v",), True),
    (("cargo", "build"), _BUILD, (), False),
    (("go", "build"), _BUILD, (), True),
)
#: Who runs a script, by the words in front of its name.
_RUNNERS: Final = (("npm", "run"), ("pnpm", "run"), ("yarn", "run"))
#: The tools that change a file and leave it there, and where each has the new text.
_WRITES: Final = ("fs_write", "fs_append", "str_replace")
_NEW_TEXT: Final = ("text", "content", "fileText", "file_text", "newStr", "new_str")
#: The endings of a text or a program. Any other file can be a key, a setting or a build pipeline.
_TEXTS: Final = frozenset(
    ".md .rst .html .css .scss .py .js .jsx .ts .tsx .vue .svelte .go .rs .java .kt .swift "
    ".c .h .cc .cpp .cs .rb .php".split()
)
#: A name with one of these in it is a secret's, or that of a file which programs or agents obey, as
#: ``vite.config.ts``, ``Package.swift``, ``SOUL.md`` and ``sitecustomize.py``. "Monkey" is one
#: too: a click is no harm. What lies in a folder of Kiro Crew's own is known by its place
#: (:func:`_is_crews_own`).
_RESERVED: Final = tuple(
    "secret credential password token key conf setup setting build webpack tasks deploy release "
    "pipeline workflow file. package. project. workspace. sitecustomize usercustomize "
    "agents claude gemini kiro.md soul. heartbeat.md skill steering".split()
)
_MAX_NAME_CHARS = 40
#: What the sentence itself says beside a name.
_BETWEEN: Final = frozenset(("in", "of", "on", "with", "this"))


@dataclass(frozen=True)
class Card:
    """One open card: what names it exactly, and what it asks, in English and Chinese."""

    slot: str
    request_id: str
    request_mid: str
    english: str
    chinese: str
    #: What a command names in its project: a folder, or a file.
    place: str = ""
    #: The one file it changes, when it is a write.
    path: str = ""
    project: str = ""

    def text(self, task: str, chinese: bool) -> str:
        """The sentence that reads it out. *task* is the task's id, as ``task 2``."""
        if chinese:
            return f"任务{task.rpartition(' ')[2]}想{self.chinese}，说同意就做。"
        return f"{task[:1].upper()}{task[1:]} wants to {self.english}. Say go ahead to allow it."


def open_card(slot: Any) -> "Card | None":
    """The oldest card *slot* waits on, or ``None`` when that one needs a click."""
    waiting = (rid for rid, future in slot._approval_futures.items() if not future.done())
    if (request_id := next(waiting, None)) is None:
        return None
    for row in chain(reversed(slot.loaded_messages()), reversed(open_card_rows(slot))):
        meta = parse_cls_meta(row.get("cls") or "") or {}
        if row.get("role") != "permission" or meta.get("resolved"):
            continue
        if request_id == meta.get("approval_id", meta.get("request_id")):
            mid = str(slot.approval_instance(request_id, row) or "")
            # The project of the turn that asks: the chat's own can be another one by now.
            project = str(meta.get("own_project") or "")
            says = _asks(meta, project) if mid else None
            return Card(slot.key, request_id, mid, *says, file_of(meta), project) if says else None
    return None  # nobody can describe it


def _asks(meta: Mapping[str, Any], project: str) -> "tuple[str, str, str] | None":
    """What it asks, in English and in Chinese, and for a command the place that it names."""
    marks = {name for name, value in meta.items() if value}
    # Granted for the very bytes the card shows, so nothing is taken out or hidden, and proven to
    # be the call of the task's own agent.
    proven = meta.get("trust_command_grantable") == "1" and meta.get("own_call") == "1"
    if not marks <= _ORDINARY_MARKS or not proven:
        return None
    if meta.get("is_shell") == "1":
        if meta.get("mcp_server"):
            return None  # a shell of another computer, where the sentence says "this" one
        here = _is_here(meta, project)
        return _in_folder(str(meta.get("full_command") or ""), project) if here else None
    path = file_of(meta) if meta.get("tool_name") in _WRITES else ""
    says = _edit(path, project) if path and meta.get("own_text") == "1" else None
    return (*says, "") if says else None


def brings_text(given: "Mapping[str, Any] | None") -> bool:
    """A write that was *given* no text empties the file, or takes something out of it."""
    return any(str((given or {}).get(name) or "").strip() for name in _NEW_TEXT)


def _given(meta: Mapping[str, Any]) -> "dict[str, Any]":
    """What the call was given, but for a command that the card shows by itself."""
    try:
        given = json.loads(str(meta.get("tool_input") or "{}"))
    except ValueError:
        return {}  # the command itself
    return given if isinstance(given, dict) else {}


def _is_here(meta: Mapping[str, Any], project: str) -> bool:
    """The call says nothing beside its command that the question leaves out, as another folder
    than the *project*'s own."""
    rest, here = _given(meta).items(), Path(project)
    # The engine joins a folder to the project's own, so "." is that one too.
    said = {name for name, value in rest if value and (name != "cwd" or here / str(value) != here)}
    return said <= {"command", "description", "explanation", "timeout"}


def _in_folder(command: str, project: str) -> "tuple[str, str, str] | None":
    """What *command* does, with the folder it goes to first, and the place it names."""
    if not command.isprintable():
        return None  # a line break or another control character: not what it looks like
    first, joined, rest = command.partition("&&")
    if not joined or first.split()[:1] != ["cd"]:
        return _command(command)
    says, target = _command(rest), first.split()[1:]
    if says is None or len(target) != 1 or _JOINS & set(first):
        return None
    folder = Path(target[0])
    if folder.is_absolute():
        if not project or not folder.is_relative_to(Path(project)):
            return None
        folder = folder.relative_to(Path(project))
    if not folder.parts:
        return says
    within = _within(says[:2], folder.parts)
    return (*within, str(folder / says[2])) if within else None


def _within(says: "tuple[str, str]", folder: "tuple[str, ...]") -> "tuple[str, str] | None":
    """*says* with the *folder* it is about, when that can be said: at most two names."""
    if len(folder) > 2 or not all(map(_name, folder)):
        return None
    if len(folder) == 1:
        return f"{says[0]} in {folder[0]}", f"在 {folder[0]} 里{says[1]}"
    outer, inner = folder  # said apart: "docs/api" is not "docs_api"
    return f"{says[0]} in the folder {inner} of {outer}", f"在 {outer} 下的 {inner} 里{says[1]}"


def _command(command: str) -> "tuple[str, str, str] | None":
    if _JOINS & set(command):
        return None
    try:
        tokens = tuple(shlex.split(command))
    except ValueError:
        return None
    for start, (english, chinese), options, files in _KNOWN:
        if tokens[: len(start)] == start:
            more = [token for token in tokens[len(start) :] if token not in options]
            # One at most: read aloud, "unit and docs" can be one name or two.
            if len(more) > 1 or (more and not (files and _file(more[0]))):
                return None
            tool = "pytest" if start[-1] == "pytest" else start[0]
            on = more[0] if more else ""
            part, part_zh = (f" on {on}", f"，范围是 {on}") if on else ("", "")
            if on in (".", "./"):
                part, part_zh = " in this folder", "，范围是这个文件夹"
            elif on == "./..." and start[0] == "go":  # this folder and every one below it
                part, part_zh = " in this folder and all folders below it", "，包括下面所有的文件夹"
            elif "..." in on:
                return None
            return f"{english} with {tool}{part}", f"用 {tool} {chinese}{part_zh}", on
    if tokens[:2] in _RUNNERS and len(tokens) == 3 and tokens[2] in _SCRIPTS:
        return (
            f"run the script {tokens[2]} with {tokens[0]}",
            f"用 {tokens[0]} 运行脚本 {tokens[2]}",
            "",
        )
    return None


def file_of(meta: Mapping[str, Any]) -> str:
    """The one file a write asks for, as the card's own grant names it: absolute, and under no
    link when the card was made. ``""`` for any other tool."""
    prefix, _, target = str(meta.get("trust_command_key") or "").rpartition(":")
    if not prefix.startswith(PATH_TRUST_KEY_PREFIX):
        return ""
    try:
        return bytes.fromhex(target).decode("utf-8")
    except ValueError:
        return ""


def is_as_read(card: Card, steering: "Iterable[str]" = (), agent: "str | None" = None) -> bool:
    """BLOCKING. The names in the question still stand for what they say. A folder that is a link can
    be another project's, with other scripts. And a file that Kiro Crew itself loads is more than a
    file: *steering* has the folders that the person named for it, and the definition of the chat's
    *agent* names files. When the disk does not tell, it is a click."""
    try:
        if card.path:
            if not is_plain_file(card.path) or _is_crews_own(card.path):
                return False
            # Screened as its loader does it, which leaves out a folder that is refused here.
            folders = (validate_file_path(str(Path(name).expanduser())) for name in steering)
            if any(at_or_under(card.path, place, candidate=True) for place in folders if place):
                return False
            return not may_load(Path(card.path), agent, card.project)
        if not card.place:
            return True
        place = Path(os.path.realpath(card.project), card.place)
        return bool(card.project) and not path_trust_unresolved(str(place))
    except (OSError, RuntimeError, ValueError):  # also a path lookup that takes too long
        return False


def _is_crews_own(path: str) -> bool:
    """BLOCKING. *path* is where Kiro Crew or an agent's program loads what it obeys or runs: in a
    folder of their own (settings, prompts, skills, agents, crons, hooks, apps). What a chat makes
    in a workspace or a worktree there is its work."""

    def below(folder: "str | Path") -> "tuple[str, ...]":
        place, top = Path(path.casefold()), Path(os.path.realpath(folder).casefold())
        return place.relative_to(top).parts if place.is_relative_to(top) else ()

    parts = below(peek_data_home())
    if parts and (len(parts) == 1 or not parts[0].startswith(WORKSPACE_DIR_NAME)):
        return True
    # The agent program's own folder can also lie in a workspace: it is the nearer one then.
    inside = [rest for rest in map(below, kiro_state_roots()) if rest]
    if inside and (not parts or len(min(inside, key=len)) < len(parts)):
        return True
    own, before = False, ""
    for part in (parts or Path(path).parts)[:-1]:  # a project can lie in ".claude" itself
        if part.startswith("."):
            own = "worktrees" not in part
        elif before.startswith(".") and part == "worktrees":
            own = False
        before = part
    return own


def is_plain_file(path: str) -> bool:
    """BLOCKING. *path* is a file and under no link, or nothing is there yet. What is written to a
    pipe, a socket or a device goes somewhere else."""
    if path_trust_unresolved(path):
        return False
    try:
        return stat.S_ISREG(os.stat(path).st_mode)
    except FileNotFoundError:
        return True  # a new one
    except (OSError, ValueError):
        return False


def _edit(path: str, project: str) -> "tuple[str, str] | None":
    """A change of one ordinary file of the chat's project."""
    if not project or not Path(path).is_relative_to(Path(project)):
        return None
    parts = Path(path).relative_to(Path(project)).parts
    if not parts or any(part.startswith(".") or _is_reserved(part) for part in parts):
        return None
    if MEMORY_DIR_NAME in map(str.casefold, Path(path).parts[:-1]):
        return None  # every session reads it, and a workspace can be any folder
    if Path(path).suffix not in _TEXTS or not _name(parts[-1]):
        return None
    says = f"change the file {parts[-1]}", f"修改文件 {parts[-1]}"
    return _within(says, parts[:-1]) if parts[:-1] else says


def _is_reserved(name: str) -> bool:
    return any(part in name.casefold() for part in _RESERVED)


def _file(text: str) -> bool:
    """*text* names a file or a folder of this one and nothing else: no option, no home."""
    path = Path(text)
    plain = all(part == "..." or _name(part) for part in path.parts)
    return bool(text) and plain and len(path.parts) <= 3 and not path.is_absolute()


def _words(name: str) -> "set[str]":
    return set(name.casefold().replace("-", "_").replace(".", "_").split("_"))


def _name(text: str) -> bool:
    """*text* can be said and heard as a name."""
    kept = text.replace("-", "").replace("_", "").replace(".", "")
    plain = kept.isalnum() and kept.isascii()
    # What reads it out takes "_test_" for the word "test" with a mark around it, also inside.
    marked = any(not (part[:1].isalnum() and part[-1:].isalnum()) for part in text.split("_"))
    # "report_in_docs" is read as "report in docs", which is also the file "report" in "docs".
    return plain and len(text) <= _MAX_NAME_CHARS and not marked and not _BETWEEN & _words(text)


#: A plain yes, in the two languages the question is asked in. No other: "fallo" is "do it" in
#: Italian and "a failure" in Spanish, and "ja, ja" is a laugh there.
_YES: Final = (
    "yes|yeah|yep|sure|ok|okay|allow|allow it|approve|approve it|approved|agree|i agree|i approve|"
    "go ahead|do it|"
    "可以|可以的|好的|好啊|行啊|是的|对的|同意|我同意|允许|批准|没问题|没有问题|做吧|去做吧|让它做|让它做吧"
).split("|")
#: One syllable is no yes in Chinese: a synthesized "否" (no) was written down as "好". They only
#: stand in front of one of two: "可以是" goes on.
_LONE: Final = ("好", "行", "是", "对")
#: Said alone they mean something, and nobody can tell what: the person hears once what to say.
_UNCLEAR: Final = frozenset(
    # "不是不要做" (I do not say that it may not) begins as a no does.
    (
        *_LONE,
        "不是",
        "没",
        "没有",
        "嗯",
        "恩",
        "唔",
        "哦",
        "噢",
        "啊",
        "呃",
        "哎",
        "mm",
        "mhm",
        "uh huh",
    )
)
#: A plain no, in any language of the dashboard: the voice may always refuse. "别坐" is how the service
#: can write "别做".
_NO: Final = (
    "no|nope|no no|not now|skip it|leave it|no skip it|no leave it|do not|dont|do not approve it|"
    "dont approve it|do not do it|dont do it|do not allow it|"
    "dont allow it|do not run it|dont run it|do not want it|dont want it|do not want that|"
    "dont want that|deny|deny it|reject|reject it|"
    "不|否|不对|拒绝|不可|不好|不行|不可以|不要|不同意|不允许|不批准|"
    "别|别做|别坐|别跑|不用|不要做|不要跑|不做|先别|先别做|先不要|先不要做|先不要跑|别弄|算了|"
    "不行不行|不行 不行|不要不要|不要 不要|不不|不 不|"
    "いいえ|だめ|だめです|やめて|許可しない|"
    "아니|아니요|안 돼|하지 마|non|refuse|nein|nicht erlauben|não|nao|нет|не надо|hayır|नहीं|मत करो|না|করো না"
).split("|")
#: What may follow a no and is still one: "不行，别做". Any other two are none, as in "do not deny it".
_NO_MORE: Final = frozenset(
    (
        "no|dont|do not|dont do it|do not do it|dont run it|do not run it|dont approve it|"
        "do not approve it|dont allow it|do not allow it|not now|"
        "别|别做|别坐|别跑|不要做|不要跑|先别|先别做|算了|不用"
    ).split("|")
)
#: Only what leaves a yes a yes: "okay now" begins something else.
_BESIDE: Final = (
    "please|thanks|thank you|fine|谢谢|啊|呀|ありがとう|です|よ|주세요|고마워|por favor|gracias|"
    "s il te plaît|s il vous plaît|merci|bitte|danke|per favore|grazie|obrigado|obrigada|"
    "пожалуйста|спасибо|lütfen|teşekkürler|कृपया|धन्यवाद|দয়া করে|ধন্যবাদ"
).split("|")
#: How a person calls the voice, also to say something else: "Okay, Kiro ... don't do it".
_CALLED = "kiro"
#: What may stand in front of a yes and not after it: "yes, just ..." goes on with a condition.
_BEFORE: Final = (_CALLED, "then", "just", "请", "这个", "那", "那就")
#: What may stand beside a no alone. With a yes it says something else: "I do it", "可以吧" (is it?),
#: "可以了" (enough).
_BESIDE_NO: Final = ("i", "我", "吧", "了")


def _heard(text: str) -> str:
    """The letters, marks and digits of *text*, with one space where anything else stood."""
    text = unicodedata.normalize("NFC", text).casefold()
    kept = "".join(ch if unicodedata.category(ch)[0] in "LMN" else " " for ch in text)
    # "It", "he" and "she" sound the same in Chinese, and the recognizer writes any of them.
    kept = kept.replace("\u4ed6", "\u5b83").replace("\u5979", "\u5b83")
    return " ".join(kept.replace("don t", "dont").split())


def _phrases(texts: "list[str]") -> "frozenset[str]":
    return frozenset(_heard(text) for text in texts)


_YES_SET, _NO_SET, _BESIDE_SET = _phrases(_YES), _phrases(_NO), _phrases([*_BESIDE, *_BEFORE])
_LONGEST: Final = max(map(len, _YES_SET | _NO_SET | _BESIDE_SET))
#: What the start of an answer can be beside a yes and a no: one syllable that is no yes yet.
_SOUND = "sound"
#: ...a word that only a no may follow, and a yes that goes on and needs another one.
_REFUSES, _GOES_ON = "refuses", "goes on"


def _spaced(ch: str) -> bool:
    """A script that puts a space between its words, unlike Chinese and Japanese."""
    return not ("\u3040" <= ch <= "\u9fff")


def is_unclear(utterance: str) -> bool:
    """Whether *utterance* is one short sound that may be a yes and may be a "no" misheard, or
    that or a yes with :data:`_CALLED` behind it, which can begin something else."""
    text = _heard(utterance)
    said = text.removesuffix(_CALLED).strip()
    return said in _UNCLEAR or (said != text and verdict(said) == YES)


def hint(chinese: bool) -> str:
    """For a person who gave no clear answer. No part of it is a yes: the microphone can hear it."""
    return "请用两三个字回答。" if chinese else "Please answer in two or three words."


def verdict(utterance: str) -> str:
    """:data:`YES` or :data:`NO` when *utterance* is nothing but that and a politeness, else
    ``""``. A bare sound, as "嗯", is none. Two that refuse are none either, as in "do not deny it",
    but for :data:`_NO_MORE`; "行不行" asks."""
    text = _heard(utterance)
    if not text or any(mark in utterance for mark in "?\uff1f\u061f"):
        return ""  # a question answers nothing
    # What each start of the text can be made of.
    made: "dict[int, set[str]]" = {0: {""}}
    for at in range(len(text)):
        for end in range(at + 1, min(len(text), at + _LONGEST) + 1):
            part = text[at:end]
            if end < len(text) and text[end] != " " and _spaced(text[end]) and _spaced(part[-1]):
                continue  # inside a word
            skip = end + (text[end : end + 1] == " ")
            for so_far in made.get(at, ()):
                if part in _YES_SET and so_far in ("", _SOUND, YES, _GOES_ON):
                    made.setdefault(skip, set()).add(YES)
                # Not when it is doubled: "好好的" is a word of its own.
                if part in _LONE and so_far in ("", _SOUND) and text[end : end + 1] != part:
                    made.setdefault(skip, set()).add(_SOUND)
                more = so_far == NO and part in _NO_MORE
                if part in _NO_SET and (so_far in ("", _REFUSES) or more):
                    made.setdefault(skip, set()).add(NO)
                if part in _BESIDE_NO and so_far in ("", _REFUSES, NO):
                    made.setdefault(skip, set()).add(so_far or _REFUSES)
                if part in _BESIDE_SET:
                    goes_on = so_far == YES and part in _BEFORE
                    made.setdefault(skip, set()).add(_GOES_ON if goes_on else so_far)
    ways = made.get(len(text), set()) - {"", _SOUND, _REFUSES, _GOES_ON}
    return ways.pop() if len(ways) == 1 else ""


__all__ = [
    "Card",
    "NO",
    "YES",
    "brings_text",
    "hint",
    "is_as_read",
    "is_plain_file",
    "is_unclear",
    "open_card",
    "verdict",
]
