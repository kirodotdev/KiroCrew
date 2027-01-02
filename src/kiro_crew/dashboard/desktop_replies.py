"""What the chat says where a desktop request ends with no agent, in the chat's reply language.

No agent writes these lines, so the languages the reply setting offers are held here. The
language is the one a prompt of the same turn would name: ``dashboard.preferred_language``,
else the one the chat was judged to be in (``kiro_crew.reply_language``), else the one the
decision model read the request in, else English.
"""

from __future__ import annotations

import asyncio
from typing import Any, NamedTuple

from kiro_crew import credential_cut
from kiro_crew.imessage.plaintext import _grapheme_boundary

#: How much of what an untitled field holds a line quotes, in characters. A title is quoted whole:
#: the names of two files can differ anywhere.
MAX_VALUE = 40


class _Lines(NamedTuple):
    """What the chat says in one language."""

    done: str
    #: After :attr:`done`: the line of the window that answers the request.
    shows: str
    #: A control left to the person; the same for a text field; for one without a title, by
    #: the start of what is in it already; and for one with nothing to go by.
    press: str
    typed: str
    typed_holds: str
    typed_any: str
    #: After each of those four: why, and whose step it is.
    yours: str
    #: A window with a password field.
    password: str
    #: A run that stopped part way and whose agent cannot be told.
    part_way: str
    #: A request whose run did not start.
    not_begun: str
    #: One whose waiting step got a plain No; and one whose Yes Kiro Crew failed to carry out.
    not_allowed: str
    yes_failed: str


_WORDS: dict[str, _Lines] = {
    "en": _Lines(
        "Done in {app}.",
        "It shows {result}.",
        "I didn't press {left} in {app}.",
        "I didn't type into {left} in {app}.",
        "I didn't type into the text field in {app} that already holds {left}.",
        "I didn't type into a text field in {app}.",
        " It may be hard to undo. Do it yourself, then ask me for the rest.",
        "I stopped in {app} because the window has a password field. Do it yourself, then ask me "
        "for the rest.",
        "I stopped part way in {app}. Look at what it shows, then ask me for the rest.",
        "I did not start this. It was stopped first, or the desktop agent was off or busy. Ask me "
        "again if you still want it.",
        "Not done: you did not allow the step that was waiting.",
        "Not done: Kiro Crew could not carry out your approval. Ask me again if you still want it.",
    ),
    "zh-CN": _Lines(
        "已在 {app} 中完成。",
        "显示 {result}。",
        "我没有按 {app} 里的 {left}。",
        "我没有在 {app} 的 {left} 里输入。",
        "我没有在 {app} 里已有内容 {left} 的文本框里输入。",
        "我没有在 {app} 的一个文本框里输入。",
        "这一步可能很难撤销。请你自己来，再让我继续。",
        "{app} 的窗口里有密码框，我已停下。请你自己来，再让我继续。",
        "我在 {app} 中做到一半停下了。请先看看它显示什么，再让我继续。",
        "这个请求没有开始：它先被停止了，或者桌面代理已关闭或正忙。如果还需要，请再告诉我一次。",
        "没有完成：你没有允许正在等待的那一步。",
        "没有完成：Kiro Crew 没能执行你的批准。如果还需要，请再告诉我一次。",
    ),
    "ja": _Lines(
        "{app} で完了しました。",
        "{result} と表示されています。",
        "{app} の {left} は押していません。",
        "{app} の {left} には入力していません。",
        "{app} の、すでに {left} と入っているテキスト欄には入力していません。",
        "{app} のテキスト欄には入力していません。",
        "元に戻しにくい可能性があります。ご自身で行ってから、続きをお申し付けください。",
        "{app} のウインドウにパスワード欄があるため、停止しました。ご自身で行ってから、続きをお申し付けください。",
        "{app} での作業を途中で止めました。表示を確認してから、続きをお申し付けください。",
        "この依頼は開始していません。先に停止されたか、デスクトップエージェントがオフまたは作業中でした。まだ必要であれば、もう一度お申し付けください。",
        "完了していません。待っていた操作が許可されませんでした。",
        "完了していません。Kiro Crew が承認を処理できませんでした。まだ必要なら、もう一度頼んでください。",
    ),
    "ko": _Lines(
        "{app}에서 완료했습니다.",
        "{result}(으)로 표시됩니다.",
        "{app}의 {left}을(를) 누르지 않았습니다.",
        "{app}의 {left}에 입력하지 않았습니다.",
        "{app}에서 이미 {left}이(가) 들어 있는 텍스트 입력란에 입력하지 않았습니다.",
        "{app}의 텍스트 입력란에 입력하지 않았습니다.",
        " 되돌리기 어려울 수 있습니다. 직접 한 다음 나머지를 요청하세요.",
        "{app} 창에 암호 입력란이 있어 멈췄습니다. 직접 한 다음 나머지를 요청하세요.",
        "{app}에서 중간에 멈췄습니다. 화면을 확인한 다음 나머지를 요청하세요.",
        "이 요청은 시작하지 않았습니다. 먼저 중지되었거나 데스크톱 에이전트가 꺼져 있거나 작업 중이었습니다. 아직 필요하면 다시 요청하세요.",
        "완료하지 않았습니다. 기다리던 단계가 허용되지 않았습니다.",
        "완료하지 않았습니다. Kiro Crew가 승인을 처리하지 못했습니다. 아직 필요하면 다시 요청하세요.",
    ),
    "es": _Lines(
        "Listo en {app}.",
        "Muestra {result}.",
        "No pulsé {left} en {app}.",
        "No escribí en {left} en {app}.",
        "No escribí en el campo de texto de {app} que ya contiene {left}.",
        "No escribí en un campo de texto de {app}.",
        " Puede ser difícil de deshacer. Hazlo tú y luego pídeme el resto.",
        "Me detuve en {app} porque la ventana tiene un campo de contraseña. Hazlo tú y luego "
        "pídeme el resto.",
        "Me detuve a medias en {app}. Mira lo que muestra y luego pídeme el resto.",
        "No empecé esto. Se detuvo antes, o el agente de escritorio estaba desactivado u ocupado. "
        "Pídemelo otra vez si todavía lo quieres.",
        "No está hecho: no permitiste el paso que estaba en espera.",
        "No está hecho: Kiro Crew no pudo aplicar tu aprobación. Pídemelo otra "
        "vez si aún lo quieres.",
    ),
    "fr": _Lines(
        "C’est fait dans {app}.",
        "Résultat affiché : {result}.",
        "Je n’ai pas appuyé sur {left} dans {app}.",
        "Je n’ai rien saisi dans {left} dans {app}.",
        "Je n’ai rien saisi dans le champ de texte de {app} qui contient déjà {left}.",
        "Je n’ai rien saisi dans un champ de texte de {app}.",
        " C’est peut-être difficile à annuler. Fais-le, puis demande-moi la suite.",
        "Je me suis arrêté dans {app}, car la fenêtre contient un champ de mot de passe. Fais-le, "
        "puis demande-moi la suite.",
        "Je me suis arrêté en cours de route dans {app}. Regarde ce qui s’affiche, puis "
        "demande-moi la suite.",
        "Je n’ai pas commencé. La demande a été arrêtée avant, ou l’agent de bureau était "
        "désactivé ou occupé. Redemande-moi si tu le veux toujours.",
        "Ce n’est pas fait : tu n’as pas autorisé l’étape en attente.",
        "Ce n’est pas fait : Kiro Crew n’a pas pu appliquer ton accord. "
        "Redemande-le-moi si tu le veux encore.",
    ),
    "de": _Lines(
        "In {app} erledigt.",
        "Angezeigt wird {result}.",
        "Ich habe {left} in {app} nicht gedrückt.",
        "Ich habe in {left} in {app} nichts eingegeben.",
        "Ich habe in das Textfeld in {app}, in dem schon {left} steht, nichts eingegeben.",
        "Ich habe in ein Textfeld in {app} nichts eingegeben.",
        " Das lässt sich vielleicht schwer rückgängig machen. Mach das selbst und bitte mich dann "
        "um den Rest.",
        "Ich habe in {app} angehalten, weil das Fenster ein Passwortfeld hat. Mach das selbst und "
        "bitte mich dann um den Rest.",
        "Ich habe in {app} mittendrin aufgehört. Sieh dir die Anzeige an und bitte mich dann um "
        "den Rest.",
        "Ich habe damit nicht angefangen. Es wurde vorher gestoppt, oder der Desktop-Agent "
        "war aus oder beschäftigt. Bitte mich noch einmal darum, wenn du es noch willst.",
        "Nicht erledigt: Du hast den wartenden Schritt nicht erlaubt.",
        "Nicht erledigt: Kiro Crew konnte deine Zustimmung nicht ausführen. "
        "Frag mich noch einmal, wenn du es noch willst.",
    ),
    "it": _Lines(
        "Fatto in {app}.",
        "Mostra {result}.",
        "Non ho premuto {left} in {app}.",
        "Non ho scritto in {left} in {app}.",
        "Non ho scritto nel campo di testo di {app} che contiene già {left}.",
        "Non ho scritto in un campo di testo di {app}.",
        " Potrebbe essere difficile da annullare. Fallo tu, poi chiedimi il resto.",
        "Mi sono fermato in {app} perché la finestra ha un campo password. Fallo tu, poi chiedimi "
        "il resto.",
        "Mi sono fermato a metà in {app}. Guarda cosa mostra, poi chiedimi il resto.",
        "Non ho iniziato. La richiesta è stata fermata prima, oppure l’agente desktop "
        "era disattivato o occupato. Chiedimelo di nuovo se lo vuoi ancora.",
        "Non fatto: non hai consentito il passaggio in attesa.",
        "Non fatto: Kiro Crew non è riuscito ad applicare la tua approvazione. "
        "Chiedimelo di nuovo se lo vuoi ancora.",
    ),
    "pt": _Lines(
        "Pronto em {app}.",
        "Mostra {result}.",
        "Não pressionei {left} em {app}.",
        "Não digitei em {left} em {app}.",
        "Não digitei no campo de texto em {app} que já contém {left}.",
        "Não digitei em um campo de texto em {app}.",
        " Pode ser difícil de desfazer. Faça isso você e depois me peça o resto.",
        "Parei em {app} porque a janela tem um campo de senha. Faça isso você e depois me peça o "
        "resto.",
        "Parei no meio do caminho em {app}. Veja o que aparece e depois me peça o resto.",
        "Não comecei isto. O pedido foi parado antes, ou o agente de desktop estava desligado ou ocupado. "
        "Peça de novo se ainda quiser.",
        "Não foi feito: você não permitiu a etapa que estava esperando.",
        "Não foi feito: o Kiro Crew não conseguiu aplicar sua aprovação. Peça "
        "de novo se ainda quiser.",
    ),
    "ru": _Lines(
        "Готово в {app}.",
        "Показано: {result}.",
        "Я не нажимаю {left} в {app}.",
        "Я ничего не ввожу в {left} в {app}.",
        "Я ничего не ввожу в {app} в текстовое поле, где уже есть {left}.",
        "Я ничего не ввожу в текстовое поле в {app}.",
        " Это может быть трудно отменить. Сделай этот шаг, а потом попроси меня продолжить.",
        "Работа в {app} остановлена: в окне есть поле пароля. Сделай этот шаг, а потом попроси "
        "меня продолжить.",
        "Работа в {app} остановлена на полпути. Посмотри, что там, а потом попроси меня "
        "продолжить.",
        "Я не начинаю эту работу: её остановили раньше, или агент рабочего стола был выключен или занят. "
        "Попроси ещё раз, если это всё ещё нужно.",
        "Не сделано: шаг, который ждал ответа, не разрешён.",
        "Не сделано: Kiro Crew не смог выполнить твоё разрешение. Попроси ещё "
        "раз, если это всё ещё нужно.",
    ),
    "tr": _Lines(
        "{app} içinde tamamlandı.",
        "Gösterilen: {result}.",
        "{app} içindeki {left} ögesine basmadım.",
        "{app} içindeki {left} alanına yazmadım.",
        "{app} içinde zaten {left} yazan metin alanına yazmadım.",
        "{app} içindeki bir metin alanına yazmadım.",
        " Geri alması zor olabilir. Kendiniz yapın, sonra kalanını benden isteyin.",
        "{app} içinde durdum, çünkü pencerede parola alanı var. Kendiniz yapın, sonra kalanını "
        "benden isteyin.",
        "{app} içinde yarıda durdum. Ne gösterdiğine bakın, sonra kalanını benden isteyin.",
        "Buna başlamadım. İstek önce durduruldu ya da masaüstü aracısı kapalı veya meşguldü. Hâlâ "
        "istiyorsanız benden yeniden isteyin.",
        "Yapılmadı: bekleyen adıma izin vermediniz.",
        "Yapılmadı: Kiro Crew onayınızı uygulayamadı. Hâlâ istiyorsanız benden yeniden isteyin.",
    ),
    "hi": _Lines(
        "{app} में हो गया।",
        "यह दिख रहा है: {result}।",
        "मैंने {app} में {left} नहीं दबाया।",
        "मैंने {app} में {left} में कुछ नहीं लिखा।",
        "मैंने {app} में उस टेक्स्ट फ़ील्ड में कुछ नहीं लिखा जिसमें पहले से {left} है।",
        "मैंने {app} में एक टेक्स्ट फ़ील्ड में कुछ नहीं लिखा।",
        " इसे वापस लेना मुश्किल हो सकता है। यह खुद करो, फिर बाकी के लिए मुझसे कहो।",
        "मैं {app} में रुक गया, क्योंकि विंडो में पासवर्ड का फ़ील्ड है। यह खुद करो, फिर बाकी के "
        "लिए मुझसे कहो।",
        "{app} में काम बीच में रुक गया। देखो कि क्या दिख रहा है, फिर बाकी के लिए मुझसे कहें।",
        "यह काम शुरू नहीं हुआ। इसे पहले ही रोक दिया गया, या डेस्कटॉप एजेंट बंद या व्यस्त था। अगर अब भी "
        "चाहिए, तो मुझसे फिर कहो।",
        "यह नहीं हुआ: जो कदम इंतज़ार में था, उसकी अनुमति नहीं मिली।",
        "यह नहीं हुआ: Kiro Crew तुम्हारी मंज़ूरी लागू नहीं कर पाया। अगर अब भी "
        "चाहिए, तो मुझसे फिर कहो।",
    ),
    "bn": _Lines(
        "{app}-এ হয়ে গেছে।",
        "দেখাচ্ছে: {result}।",
        "আমি {app}-এ {left} চাপিনি।",
        "আমি {app}-এ {left}-এ কিছু লিখিনি।",
        "আমি {app}-এ আগে থেকেই {left} থাকা লেখার ঘরে কিছু লিখিনি।",
        "আমি {app}-এ একটি লেখার ঘরে কিছু লিখিনি।",
        " এটা ফেরানো কঠিন হতে পারে। নিজে করো, তারপর বাকিটা আমাকে বলো।",
        "আমি {app}-এ থেমেছি, কারণ উইন্ডোতে পাসওয়ার্ডের ঘর আছে। নিজে করো, তারপর বাকিটা আমাকে বলো।",
        "{app}-এ কাজ মাঝপথে থেমেছে। কী দেখাচ্ছে দেখো, তারপর বাকিটা আমাকে বলো।",
        "এই কাজ শুরু হয়নি। এটা আগেই থামানো হয়েছে, অথবা ডেস্কটপ এজেন্ট বন্ধ বা ব্যস্ত ছিল। এখনও চাইলে "
        "আমাকে আবার বলো।",
        "এটা হয়নি: যে ধাপটি অপেক্ষায় ছিল, তার অনুমতি মেলেনি।",
        "এটা হয়নি: Kiro Crew তোমার অনুমোদন কার্যকর করতে পারেনি। এখনও চাইলে আমাকে আবার বলো।",
    ),
}
#: Chinese for a request in Traditional characters.
_TRADITIONAL = _Lines(
    "已在 {app} 中完成。",
    "顯示 {result}。",
    "我沒有按 {app} 裡的 {left}。",
    "我沒有在 {app} 的 {left} 裡輸入。",
    "我沒有在 {app} 裡已有內容 {left} 的文字欄位裡輸入。",
    "我沒有在 {app} 的一個文字欄位裡輸入。",
    "這一步可能很難復原。請你自己來，再讓我繼續。",
    "{app} 的視窗裡有密碼欄位，我已停下。請你自己來，再讓我繼續。",
    "我在 {app} 中做到一半停下了。請先看看它顯示什麼，再讓我繼續。",
    "這個請求沒有開始：它先被停止了，或者桌面代理已關閉或正忙。如果還需要，請再告訴我一次。",
    "沒有完成：你沒有允許正在等待的那一步。",
    "沒有完成：Kiro Crew 沒能執行你的批准。如果還需要，請再告訴我一次。",
)
#: The languages a chat is judged to be in (``reply_language.NAMES``), as the setting names them.
_JUDGED = {"zh": "zh-CN", "ja": "ja", "ko": "ko"}


async def words(turn: Any, outcome: Any) -> str:
    """The line for *outcome* at the end of *turn*. ``""`` after a stop."""
    from kiro_crew.computer_use.desktop_agent import loop
    from kiro_crew.computer_use.structured import FIELD_ROLES

    if outcome.kind == loop.STOPPED:
        return ""
    lines = await _language(turn.slot, turn.message, outcome.language)
    if outcome.kind == loop.DONE:
        line = f"{lines.done} {lines.shows}" if outcome.result else lines.done
    elif outcome.kind == loop.HANDOVER:
        line = lines.part_way
    elif not outcome.left:
        line = lines.password
    else:
        name = outcome.left_label
        if outcome.left.partition(" ")[0] not in FIELD_ROLES:
            line = lines.press
        elif name:
            line = lines.typed
        else:
            # Quoted alone, what is in a field would read as the text to type.
            # A mark for what was left out is nothing to find it by.
            held = outcome.left_held
            name = "" if held == credential_cut.MARK else _start(held)
            line = lines.typed_holds if name else lines.typed_any
        return line.format(app=outcome.app, left=f'"{name}"') + lines.yours
    return line.format(app=outcome.app, result=outcome.result)


def _start(text: str) -> str:
    """The first words of *text*, or its first characters where no spaces part them."""
    if len(text) <= MAX_VALUE:
        return text
    cut = text[: _grapheme_boundary(text, MAX_VALUE)]
    return cut.rsplit(" ", 1)[0].rstrip(" ,.;:") + "…"


async def not_begun(turn: Any) -> str:
    """The line for a request of the panel whose run did not start."""
    return (await _language(turn.slot, turn.message, "")).not_begun


async def not_allowed(slot: Any, *, failed: bool = False) -> str:
    """The line for the newest request of the chat *slot*, or the newest run of its routine,
    whose waiting step got a plain No, or a yes that *failed* in Kiro Crew."""
    name = said = ""
    for row in reversed(slot.messages):
        name = (row.get("meta") or {}).get("routine") or ""
        said = row["content"] if row["role"] == "user" else name
        if said:
            break
    kept = slot.reply_language
    lines = await _language(slot, said, "")
    if name:  # it decides for this line, not for what the person writes here next
        slot.reply_language = kept
    return lines.yes_failed if failed else lines.not_allowed


async def _language(slot: Any, message: str, asked: str) -> _Lines:
    from kiro_crew import reply_language
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig

    cfg: Any = live.snapshot() or await asyncio.to_thread(KiroCrewConfig.load)
    # Judged and kept on the chat as a turn of the agent does it.
    slot.reply_language, judged = reply_language.turn_language(slot.reply_language, message, cfg)
    fixed = cfg.dashboard.preferred_language
    if fixed in _WORDS:
        return _WORDS[fixed]
    code = _JUDGED.get(judged) or asked
    if code == "zh-CN" and _is_traditional(message):
        return _TRADITIONAL
    return _WORDS.get(code, _WORDS["en"])


def _is_traditional(text: str) -> bool:
    """Whether *text* has more characters that only Traditional Chinese writes than ones that
    only Simplified does, by the character set each was given."""

    def only(there: str, other: str) -> int:
        return sum(bool(c.encode(there, "ignore")) and not c.encode(other, "ignore") for c in text)

    traditional, simplified = only("big5", "gb2312"), only("gb2312", "big5")
    if traditional == simplified:
        # Traditional ones that the other set has too, for names: a hint, and no more.
        return any(c in text for c in "後於乾徵")
    return traditional > simplified


__all__ = ["not_allowed", "not_begun", "words"]
