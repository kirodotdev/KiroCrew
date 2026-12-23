"""The warm welcome, written by the gateway (RFC ``rfc-delayed-task-brief.md`` 3.11).

A short, plain recap in the owner's language, in four parts: the goal, what needs
the owner, what is being done now, and what comes after. Every state, count and
time is the gateway's own read: the work ledger, the Board's "waits on you" test
(``awaits_person``, which needs the conductor's current ``ask`` record) and this
welcome's live pull-request read. What needs the owner is a count and one line per
question, at most :data:`MAX_NEEDS` of them: the why, the options and the pick stay
on the question itself, so a thread with many open questions still gets a short
recap. An item whose worker names a person but that the conductor has not relayed
yet is not waiting on the owner: it reads under "Being done now" as the main chat
checking it. No model writes any of it, and nothing here says who wrote a record.

:func:`render` returns markdown; every ledger string reaches it through *clean*.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from kiro_crew.dashboard import warm_task_brief_inputs as inputs
from kiro_crew.preview_text import strip_markdown_preview
from kiro_crew.work_vocab import (
    WORK_ASK_LABEL_CHARS,
    WORK_ASK_OUTCOME_CHARS,
    WORK_ASK_WHAT_CHARS,
    WORK_ASK_WHY_CHARS,
)

_MAX_GOAL = 300
_MAX_TITLE = 200
# The ask record's own cap (work_vocab), so the welcome never cuts what the store kept.
_MAX_LABEL = WORK_ASK_LABEL_CHARS
#: Lines under "Needs you"; the rest is counted in one "and N more" line.
MAX_NEEDS = 3

_KEYS = (
    "goal", "needs", "nothing", "options_below", "doing", "next", "plan", "checked",
    "question_card", "change_card", "waiting", "progress", "blocked", "question", "done",
    "started", "merged", "closed", "draft", "open", "conflicts", "failed", "pending",
    "passed", "not_read", "changes_requested", "approved", "review_required", "not_checked",
    "never", "reply", "github", "tap_reply", "checking", "more",
)  # fmt: skip
# One "|"-separated row per language, in _KEYS order.
_ROWS = {
    "en": "Goal|Needs you|Nothing needs you right now."
    "|The choices are in the buttons below.|Being done now|Comes after|plan"
    "|checked {at}|question card|change card|waiting on you|in progress"
    "|blocked|has a question|reported done|started, no report yet|merged"
    "|closed|draft|open|conflicts|{n} checks failed|{n} checks running"
    "|checks passed|checks not fully read|changes requested|approved"
    "|review required|not read since {at}|not read|answered a follow-up"
    "|GitHub {at}|Tap an option below to reply.|main chat is on it"
    "|and {n} more",
    "zh": "目标|需要你|现在不需要你做什么。|选项在下面的按钮里。|正在做|之后|计划"
    "|{at} 核实|问题卡片|变更卡片|等你处理|进行中|卡住了|有问题|报了完成"
    "|已开始，还没汇报|已合并|已关闭|草稿|开着|有冲突|{n} 项检查失败"
    "|{n} 项检查在跑|检查全过|检查没读全|要求修改|已批准|等审阅|{at} 后没读到"
    "|没读到|回答了追问|GitHub {at}|点下面的选项，就是发出你的回复。"
    "|主聊天在处理|还有 {n} 项",
    "ja": "目標|あなたの番|今あなたにお願いすることはありません。"
    "|選択肢は下のボタンにあります。|進行中の作業|この後|予定|{at} 確認"
    "|質問カード|変更カード|あなた待ち|進行中|止まっています|質問あり"
    "|完了報告|開始済み、報告はまだ|マージ済み|クローズ|ドラフト|オープン"
    "|競合あり|{n} 件のチェック失敗|{n} 件のチェック実行中|チェック成功"
    "|チェック未読|修正依頼|承認済み|レビュー待ち|{at} から未読|未読"
    "|追加の質問に回答|GitHub {at}"
    "|下の選択肢を押すと、それがあなたの返信になります。"
    "|メインチャットが対応中|ほか {n} 件",
    "ko": "목표|확인 필요|지금은 하실 일이 없어요.|선택지는 아래 버튼에 있어요."
    "|지금 하는 일|다음 계획|계획|{at} 확인|질문 카드|변경 카드|답변 대기"
    "|진행 중|막힘|질문 있음|완료 보고|시작함, 아직 보고 없음|병합됨|닫힘"
    "|초안|열림|충돌|검사 {n}개 실패|검사 {n}개 실행 중|검사 통과"
    "|검사 다 못 읽음|변경 요청|승인됨|리뷰 필요|{at} 이후 못 읽음|못 읽음"
    "|추가 질문에 답함|GitHub {at}"
    "|아래 선택지를 누르면 그대로 답장이 보내져요.|메인 채팅이 처리 중"
    "|외 {n}건",
    "ru": "Цель|Нужно от вас|Сейчас от вас ничего не нужно."
    "|Варианты — в кнопках ниже.|Делается сейчас|Дальше|план|проверено в {at}"
    "|карточка вопроса|карточка изменения|ждёт вас|в работе|застряло"
    "|есть вопрос|сдано|начато, отчёта нет|слит|закрыт|черновик|открыт"
    "|конфликты|упало проверок: {n}|идёт проверок: {n}|проверки прошли"
    "|проверки прочитаны не все|просят правки|одобрен|ждёт ревью"
    "|не прочитано с {at}|не прочитано|ответил на уточнение|GitHub {at}"
    "|Нажмите вариант ниже, чтобы ответить.|основной чат разбирается"
    "|и ещё {n}",
    "uk": "Мета|Потрібно від вас|Зараз від вас нічого не потрібно."
    "|Варіанти — у кнопках нижче.|Виконується зараз|Далі|план"
    "|перевірено о {at}|картка запитання|картка зміни|чекає на вас|у роботі"
    "|застрягло|є запитання|здано|розпочато, звіту ще немає|злито|закрито"
    "|чернетка|відкрито|конфлікти|перевірки не пройшли: {n}"
    "|перевірки тривають: {n}|перевірки пройшли|не всі перевірки прочитано"
    "|запитано зміни|схвалено|чекає на перегляд|не прочитано з {at}"
    "|не прочитано|надано відповідь на уточнення|GitHub {at}"
    "|Натисніть варіант нижче, щоб відповісти.|основний чат цим займається"
    "|і ще {n}",
    "hi": "लक्ष्य|आपसे चाहिए|अभी आपको कुछ नहीं करना है।"
    "|विकल्प नीचे के बटनों में हैं।|अभी चल रहा है|आगे|योजना|{at} पर जाँचा"
    "|सवाल कार्ड|बदलाव कार्ड|आपका इंतज़ार|चल रहा|अटका है|सवाल है|पूरा बताया"
    "|शुरू हुआ, रिपोर्ट नहीं|मर्ज हुआ|बंद|ड्राफ़्ट|खुला|टकराव|{n} जाँच विफल"
    "|{n} जाँच चल रही|जाँच पास|जाँच पूरी नहीं पढ़ी|बदलाव माँगे|मंज़ूर"
    "|समीक्षा बाकी|{at} से नहीं पढ़ा|नहीं पढ़ा|आगे के सवाल का जवाब दिया"
    "|GitHub {at}|जवाब देने के लिए नीचे कोई विकल्प दबाएँ।"
    "|मुख्य चैट देख रहा है|{n} और",
    "bn": "লক্ষ্য|আপনার কাছে দরকার|এখন আপনার কিছু করার নেই।"
    "|বিকল্পগুলো নিচের বোতামে আছে।|এখন যা চলছে|এরপর|পরিকল্পনা|{at}-এ যাচাই"
    "|প্রশ্ন কার্ড|পরিবর্তন কার্ড|আপনার অপেক্ষায়|চলছে|আটকে আছে|প্রশ্ন আছে"
    "|শেষ জানিয়েছে|শুরু হয়েছে, রিপোর্ট নেই|মার্জ হয়েছে|বন্ধ|খসড়া|খোলা"
    "|দ্বন্দ্ব|{n}টি যাচাই ব্যর্থ|{n}টি যাচাই চলছে|যাচাই পাস"
    "|যাচাই পুরো পড়া হয়নি|পরিবর্তন চাওয়া|অনুমোদিত|রিভিউ বাকি"
    "|{at} থেকে পড়া হয়নি|পড়া হয়নি|পরের প্রশ্নের উত্তর দিয়েছে|GitHub {at}"
    "|উত্তর দিতে নিচের একটি বিকল্প চাপুন।|মূল চ্যাট দেখছে|আরও {n}টি",
}
WORDS: dict[str, dict[str, str]] = {
    lang: dict(zip(_KEYS, row.split("|"), strict=True)) for lang, row in _ROWS.items()
}
# Two words joined, per script.
_SEP = {"zh": "，", "ja": "、"}
_COLON = {"zh": "：", "ja": "："}
_PARENS = {"zh": ("（", "）"), "ja": ("（", "）")}
# Words of one fact list, per script.
_LIST = {"zh": "、", "ja": "・"}

_TASK_STATUSES = ("progress", "blocked", "question", "done", "reply")


def pr_words(entry: Mapping[str, Any] | None, words: Mapping[str, str]) -> list[str]:
    """One live read as words, bad facts first. A failed read says since when.
    Value words are case-folded: GitHub answers ``MERGED`` as readily as ``merged``."""
    if entry is None:
        return []
    if entry.get("checked") is not True:
        since = str(entry.get("not_checked_since") or "never")
        return [words["never"] if since == "never" else words["not_checked"].format(at=since)]
    bad: list[str] = []
    good: list[str] = []
    state = str(entry.get("state") or "").lower()
    if state in ("merged", "draft", "open"):
        good.append(words[state])
    elif state == "closed":
        bad.append(words["closed"])
    if str(entry.get("mergeable") or "").lower() in ("conflicting", "dirty"):
        bad.append(words["conflicts"])
    review = str(entry.get("review") or "").lower()
    if review == "changes_requested":
        bad.append(words[review])
    elif review in ("approved", "review_required"):
        good.append(words[review])
    checks = entry.get("checks")
    if isinstance(checks, Mapping):
        failed, pending = _count(checks.get("failed")), _count(checks.get("pending"))
        if failed:
            bad.append(words["failed"].format(n=failed))
        if pending:
            good.append(words["pending"].format(n=pending))
        if not failed and not pending and not checks.get("unknown") and checks.get("passed"):
            good.append(words["passed"])
    elif isinstance(checks, str) and checks:
        good.append(words["not_read"])
    return bad + good


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _pr_part(
    item: Mapping[str, Any],
    live: Mapping[str, Mapping[str, Any]],
    words: Mapping[str, str],
    language: str,
) -> str:
    """``repo#N: words`` for the item's ledger PR when this welcome read it, else ""."""
    ref = inputs.ledger_ref(item)
    entry = live.get(ref.url) if ref is not None else None
    if ref is None or entry is None:
        return ""
    said = pr_words(entry, words)
    # The PR's own read time: a cached read keeps the time GitHub was read, never
    # the time the ledger was.
    if entry.get("checked") is True and entry.get("read_at"):
        said.append(words["github"].format(at=entry["read_at"]))
    colon = _COLON.get(language, ": ")
    return f"{ref.repo}#{ref.number}" + (
        colon + _LIST.get(language, ", ").join(said) if said else ""
    )


def _current_ask(item: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The item's ``ask`` record. The caller has already cleared a record that a
    later report made stale, by the ledger's own event order
    (``work_ledger_board.ask_is_current``)."""
    record = item.get("ask")
    return record if isinstance(record, Mapping) else None


def _task_word(item: Mapping[str, Any], words: Mapping[str, str]) -> str:
    status = item.get("status")
    return words[status] if status in _TASK_STATUSES else words["started"]


def _join(parts: Sequence[str], language: str) -> str:
    return _SEP.get(language, ", ").join(p for p in parts if p)


def _question_text(value: object, clean: Callable[[object, int], str]) -> str:
    """Normalize an ask like ``member_waiting`` normalizes an options reply. Only
    for text not stripped yet: a second pass reads ``__init__`` as bold."""
    return clean(strip_markdown_preview(value) if isinstance(value, str) else value, _MAX_TITLE)


@dataclass(frozen=True)
class _Need:
    """One unique thing waiting on the owner: its shown line, and the decision
    facts only the digest render writes."""

    line: str
    facts: str = ""


def _ask_facts(record: Mapping[str, Any], clean: Callable[[object, int], str]) -> str:
    """An ask's decision fields at the store's own caps, never ``written_at``,
    so new advice changes the digest and rewritten identical advice does not."""
    options = [o for o in record.get("options") or [] if isinstance(o, Mapping)]
    fields = [
        clean(record.get("what"), WORK_ASK_WHAT_CHARS),
        clean(record.get("why"), WORK_ASK_WHY_CHARS),
        *(clean(o.get(k), WORK_ASK_OUTCOME_CHARS) for o in options for k in ("label", "outcome")),
        clean(record.get("pick"), WORK_ASK_LABEL_CHARS),
        clean(record.get("pick_why"), WORK_ASK_OUTCOME_CHARS),
    ]
    return json.dumps(fields, ensure_ascii=False)


def render(
    *,
    language: str,
    goal: str,
    items: Sequence[Mapping[str, Any]],
    awaits: Mapping[str, bool],
    waiting: Sequence[Mapping[str, Any]],
    checking: Collection[str] = (),
    live: Sequence[Mapping[str, Any]],
    checked_at: str,
    clean: Callable[[object, int], str],
    terminal: Callable[[object], bool],
    cap_needs: bool = True,
) -> str:
    """The welcome as markdown: goal, what needs you, being done now, comes after.

    *awaits* is the Board's ``awaits_person`` per open item id, which needs the
    conductor's current ``ask`` record; *checking* the open item ids whose worker
    names a person but that carry no current record yet: they read under "Being done now" as the main chat
    checking them, never as waiting on you. *waiting* the thread's other open
    questions (question cards, change cards and a reply's ``[OPTIONS:]`` line);
    *live* this welcome's PR reads; *checked_at* the HH:MM the ledger was read. The
    ``[OPTIONS:]`` chip row is not drawn here: the caller appends main's copy
    unchanged. *cap_needs* False is the digest render: every waiting entry, each
    with its decision facts."""
    words = WORDS.get(language, WORDS["en"])
    colon = _COLON.get(language, ": ")
    left, right = _PARENS.get(language, (" (", ")"))
    by_url = {str(e.get("url")): e for e in live if e.get("url")}
    checked = words["checked"].format(at=checked_at) if checked_at else ""
    open_items = [i for i in items if i.get("item_id") and not terminal(i.get("state"))]

    # The one list of unique things waiting on the owner; every view derives from it.
    needs: list[_Need] = []
    # (line index, cleaned ``what``) of each recorded ask
    asked: list[tuple[int, str]] = []
    # The needs line the copied chip row answers; it always stays visible.
    chip_line: int | None = None
    doing: list[str] = []
    after: list[str] = []
    for item in open_items:
        record = _current_ask(item)
        # The item's own name; the record's ``what`` names it only where it waits on
        # the owner, since a running or planned item is not that question.
        title = clean(item.get("title") or item.get("item_id"), _MAX_TITLE)
        pr = _pr_part(item, by_url, words, language)
        if awaits.get(str(item["item_id"])):
            title = _question_text((record or {}).get("what"), clean) or title
            state = _join([words["waiting"], pr, checked], language)
            facts = _ask_facts(record, clean) if record else ""
            needs.append(_Need(f"- {title}{left}{state}{right}", facts))
            if record:
                asked.append((len(needs) - 1, _question_text(record.get("what"), clean)))
        elif str(item["item_id"]) in checking:
            state = _join([words["checking"], pr, checked], language)
            doing.append(f"- {title}{left}{state}{right}")
        elif item.get("worker_session_key") or item.get("status"):
            state = _join([_task_word(item, words), pr, checked], language)
            doing.append(f"- {title}{left}{state}{right}")
        else:
            after.append(f"- {title}{left}{words['plan']}{right}")
    for entry in waiting:
        kind = entry.get("kind")
        # An options reply's text is stripped already (``member_waiting``); a
        # card's is not.
        raw = entry.get("text")
        text = clean(raw, _MAX_TITLE) if kind == "options" else _question_text(raw, clean)
        choices = json.dumps(
            [clean(o, _MAX_LABEL) for o in entry.get("options") or []], ensure_ascii=False
        )
        if kind == "options":
            labels = [clean(o, _MAX_LABEL) for o in entry.get("options") or []]
            labels = [label for label in labels if label]
            # A reply that asks a recorded question word for word is that ask's
            # entry; every other reply keeps its own line.
            same = [at for at, what in asked if text and what == text]
            if same:
                chip_line = same[0]
                continue
            # A reply that was only its choices has no text: never a bare "-",
            # which markdown reads as a heading underline.
            needs.append(_Need(f"- {text}" if text else f"- {words['options_below']}", choices))
            if labels:
                chip_line = len(needs) - 1
            continue
        if kind not in ("question", "card"):
            continue
        tag = words["change_card" if kind == "card" else "question_card"]
        needs.append(_Need(f"- {text}{left}{tag}{right}" if text else f"- {tag}", choices))

    lines = [f"**{words['goal']}**{colon}{clean(goal, _MAX_GOAL)}", ""]
    if needs:
        lines.append(f"**{words['needs']}**{left}{len(needs)}{right}")
        if not cap_needs:
            for need in needs:
                lines += [need.line, f"  {need.facts}"] if need.facts else [need.line]
        else:
            shown = needs[:MAX_NEEDS]
            if chip_line is not None and chip_line >= MAX_NEEDS:
                shown = needs[: MAX_NEEDS - 1] + [needs[chip_line]]
            lines.extend(need.line for need in shown)
            if len(needs) > MAX_NEEDS:
                lines.append(f"- {words['more'].format(n=len(needs) - MAX_NEEDS)}")
    else:
        lines += [f"**{words['needs']}**", words["nothing"]]
    if doing:
        lines += ["", f"**{words['doing']}**", *doing]
    if after:
        lines += ["", f"**{words['next']}**", *after]
    return "\n".join(lines)
