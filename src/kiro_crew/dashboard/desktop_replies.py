"""What the chat says when a fast desktop run ends its turn, in the chat's reply language.

No agent writes these lines, so the languages the reply setting offers are held here. The
language is the one a prompt of the same turn would name: ``dashboard.preferred_language``,
else the one the chat was judged to be in (``kiro_crew.reply_language``), else the one the
decision model read the request in, else English.
"""

from __future__ import annotations

import asyncio
from typing import Any

#: By language: done; the line that answers it; a press and a text left to the person; a password
#: field; a run that stopped part way and whose agent cannot be told.
_WORDS: dict[str, tuple[str, str, str, str, str, str]] = {
    "en": (
        "Done in {app}.",
        "It shows {result}.",
        "I didn't press {left} in {app}. It may be hard to undo. Press it yourself, then "
        "ask me for the rest.",
        "I didn't type into {left} in {app}. It may be hard to undo. Do it yourself, "
        "then ask me for the rest.",
        "I stopped in {app} because the window has a password field. Do this step yourself, "
        "then ask me for the rest.",
        "I stopped part way in {app}. Look at what it shows, then ask me for the rest.",
    ),
    "zh-CN": (
        "已在 {app} 中完成。",
        "显示 {result}。",
        "我没有按 {app} 里的 {left}，这一步可能很难撤销。请你自己按，再让我继续。",
        "我没有在 {app} 的 {left} 里输入，这一步可能很难撤销。请你自己来，再让我继续。",
        "{app} 的窗口里有密码框，我已停下。请你自己做这一步，再让我继续。",
        "我在 {app} 中做到一半停下了。请先看看它显示什么，再让我继续。",
    ),
    "ja": (
        "{app} で完了しました。",
        "{result} と表示されています。",
        "{app} の {left} は押していません。元に戻しにくい可能性があります。ご自身で押してから、続きをお申し付けください。",
        "{app} の {left} には入力していません。元に戻しにくい可能性があります。ご自身で入力してから、続きをお申し付けください。",
        "{app} のウインドウにパスワード欄があるため、停止しました。この手順はご自身で行い、続きをお申し付けください。",
        "{app} での作業を途中で止めました。表示を確認してから、続きをお申し付けください。",
    ),
    "ko": (
        "{app}에서 완료했습니다.",
        "{result}(으)로 표시됩니다.",
        "{app}의 {left}을(를) 누르지 않았습니다. 되돌리기 어려울 수 있습니다. 직접 누른 다음 나머지를 요청하세요.",
        "{app}의 {left}에 입력하지 않았습니다. 되돌리기 어려울 수 있습니다. 직접 입력한 다음 나머지를 요청하세요.",
        "{app} 창에 암호 입력란이 있어 멈췄습니다. 이 단계를 직접 한 다음 나머지를 요청하세요.",
        "{app}에서 중간에 멈췄습니다. 화면을 확인한 다음 나머지를 요청하세요.",
    ),
    "es": (
        "Listo en {app}.",
        "Muestra {result}.",
        "No pulsé {left} en {app}. Puede ser difícil de deshacer. Púlsalo tú y luego "
        "pídeme el resto.",
        "No escribí en {left} en {app}. Puede ser difícil de deshacer. Hazlo tú y luego "
        "pídeme el resto.",
        "Me detuve en {app} porque la ventana tiene un campo de contraseña. Haz este paso tú y "
        "luego pídeme el resto.",
        "Me detuve a medias en {app}. Mira lo que muestra y luego pídeme el resto.",
    ),
    "fr": (
        "C’est fait dans {app}.",
        "Résultat affiché : {result}.",
        "Je n’ai pas appuyé sur {left} dans {app}. C’est peut-être difficile à annuler. "
        "Appuie dessus, puis demande-moi la suite.",
        "Je n’ai rien saisi dans {left} dans {app}. C’est peut-être difficile à annuler. "
        "Fais-le, puis demande-moi la suite.",
        "Je me suis arrêté dans {app}, car la fenêtre contient un champ de mot de passe. Fais "
        "cette étape, puis demande-moi la suite.",
        "Je me suis arrêté en cours de route dans {app}. Regarde ce qui s’affiche, puis "
        "demande-moi la suite.",
    ),
    "de": (
        "In {app} erledigt.",
        "Angezeigt wird {result}.",
        "Ich habe {left} in {app} nicht gedrückt. Das lässt sich vielleicht schwer "
        "rückgängig machen. Drück selbst darauf und bitte mich dann um den Rest.",
        "Ich habe in {left} in {app} nichts eingegeben. Das lässt sich vielleicht schwer "
        "rückgängig machen. Mach das selbst und bitte mich dann um den Rest.",
        "Ich habe in {app} angehalten, weil das Fenster ein Passwortfeld hat. Mach diesen "
        "Schritt selbst und bitte mich dann um den Rest.",
        "Ich habe in {app} mittendrin aufgehört. Sieh dir die Anzeige an und bitte mich "
        "dann um den Rest.",
    ),
    "it": (
        "Fatto in {app}.",
        "Mostra {result}.",
        "Non ho premuto {left} in {app}. Potrebbe essere difficile da annullare. Premilo "
        "tu, poi chiedimi il resto.",
        "Non ho scritto in {left} in {app}. Potrebbe essere difficile da annullare. "
        "Fallo tu, poi chiedimi il resto.",
        "Mi sono fermato in {app} perché la finestra ha un campo password. Fai tu questo "
        "passaggio, poi chiedimi il resto.",
        "Mi sono fermato a metà in {app}. Guarda cosa mostra, poi chiedimi il resto.",
    ),
    "pt": (
        "Pronto em {app}.",
        "Mostra {result}.",
        "Não pressionei {left} em {app}. Pode ser difícil de desfazer. Pressione você e "
        "depois me peça o resto.",
        "Não digitei em {left} em {app}. Pode ser difícil de desfazer. Faça isso você e "
        "depois me peça o resto.",
        "Parei em {app} porque a janela tem um campo de senha. Faça esta etapa você e depois "
        "me peça o resto.",
        "Parei no meio do caminho em {app}. Veja o que aparece e depois me peça o resto.",
    ),
    "ru": (
        "Готово в {app}.",
        "Показано: {result}.",
        "Я не нажимаю {left} в {app}. Это может быть трудно отменить. "
        "Сделай этот шаг, а потом попроси меня продолжить.",
        "Я ничего не ввожу в {left} в {app}. Это может быть трудно отменить. "
        "Сделай этот шаг, а потом попроси меня продолжить.",
        "Работа в {app} остановлена: в окне есть поле пароля. Сделай этот шаг, а потом попроси "
        "меня продолжить.",
        "Работа в {app} остановлена на полпути. Посмотри, что там, а потом попроси меня "
        "продолжить.",
    ),
    "tr": (
        "{app} içinde tamamlandı.",
        "Gösterilen: {result}.",
        "{app} içindeki {left} ögesine basmadım. Geri alması zor olabilir. Kendiniz "
        "basın, sonra kalanını benden isteyin.",
        "{app} içindeki {left} alanına yazmadım. Geri alması zor olabilir. Kendiniz "
        "yapın, sonra kalanını benden isteyin.",
        "{app} içinde durdum, çünkü pencerede parola alanı var. Bu adımı kendiniz yapın, sonra "
        "kalanını benden isteyin.",
        "{app} içinde yarıda durdum. Ne gösterdiğine bakın, sonra kalanını benden isteyin.",
    ),
    "hi": (
        "{app} में हो गया।",
        "यह दिख रहा है: {result}।",
        "मैंने {app} में {left} नहीं दबाया। इसे वापस लेना मुश्किल हो सकता है। इसे खुद "
        "दबाओ, फिर बाकी के लिए मुझसे कहो।",
        "मैंने {app} में {left} में कुछ नहीं लिखा। इसे वापस लेना मुश्किल हो सकता है। यह "
        "खुद करो, फिर बाकी के लिए मुझसे कहो।",
        "मैं {app} में रुक गया, क्योंकि विंडो में पासवर्ड का फ़ील्ड है। यह कदम खुद करो, फिर "
        "बाकी के लिए मुझसे कहो।",
        "{app} में काम बीच में रुक गया। देखो कि क्या दिख रहा है, फिर बाकी के लिए मुझसे कहें।",
    ),
    "bn": (
        "{app}-এ হয়ে গেছে।",
        "দেখাচ্ছে: {result}।",
        "আমি {app}-এ {left} চাপিনি। এটা ফেরানো কঠিন হতে পারে। নিজে চাপো, তারপর বাকিটা "
        "আমাকে বলো।",
        "আমি {app}-এ {left}-এ কিছু লিখিনি। এটা ফেরানো কঠিন হতে পারে। নিজে করো, তারপর "
        "বাকিটা আমাকে বলো।",
        "আমি {app}-এ থেমেছি, কারণ উইন্ডোতে পাসওয়ার্ডের ঘর আছে। এই ধাপটা নিজে করো, তারপর "
        "বাকিটা আমাকে বলো।",
        "{app}-এ কাজ মাঝপথে থেমেছে। কী দেখাচ্ছে দেখো, তারপর বাকিটা আমাকে বলো।",
    ),
}
#: Chinese for a request in Traditional characters.
_TRADITIONAL = (
    "已在 {app} 中完成。",
    "顯示 {result}。",
    "我沒有按 {app} 裡的 {left}，這一步可能很難復原。請你自己按，再讓我繼續。",
    "我沒有在 {app} 的 {left} 裡輸入，這一步可能很難復原。請你自己來，再讓我繼續。",
    "{app} 的視窗裡有密碼欄位，我已停下。請你自己做這一步，再讓我繼續。",
    "我在 {app} 中做到一半停下了。請先看看它顯示什麼，再讓我繼續。",
)
#: The languages a chat is judged to be in (``reply_language.NAMES``), as the setting names them.
_JUDGED = {"zh": "zh-CN", "ja": "ja", "ko": "ko"}


async def words(turn: Any, outcome: Any) -> str:
    """The line for *outcome* at the end of *turn*. ``""`` after a stop."""
    from kiro_crew.computer_use.desktop_agent import loop
    from kiro_crew.computer_use.structured import FIELD_ROLES

    if outcome.kind == loop.STOPPED:
        return ""
    done, shows, press, typed, password, part_way = await _language(turn, outcome.language)
    # The kind of control goes without saying, unless it is all there is to say.
    kind, _space, name = outcome.left.partition(" ")
    if outcome.kind == loop.DONE:
        line = f"{done} {shows}" if outcome.result else done
    elif outcome.kind == loop.HANDOVER:
        line = part_way
    else:
        line = password if not kind else typed if kind in FIELD_ROLES else press
    return line.format(app=outcome.app, result=outcome.result, left=name or kind)


async def _language(turn: Any, asked: str) -> "tuple[str, str, str, str, str, str]":
    from kiro_crew import reply_language
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig

    cfg: Any = live.snapshot() or await asyncio.to_thread(KiroCrewConfig.load)
    slot = turn.slot
    # Judged and kept on the chat as a turn of the agent does it.
    slot.reply_language, judged = reply_language.turn_language(
        slot.reply_language, turn.message, cfg
    )
    fixed = cfg.dashboard.preferred_language
    if fixed in _WORDS:
        return _WORDS[fixed]
    code = _JUDGED.get(judged) or asked
    if code == "zh-CN" and _is_traditional(turn.message):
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


__all__ = ["words"]
