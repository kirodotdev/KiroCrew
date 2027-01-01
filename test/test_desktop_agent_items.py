"""What of a window is a person's own press, by name and kind (``desktop_agent/items.py``)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from kiro_crew.computer_use.desktop_agent import never
from kiro_crew.computer_use.desktop_agent.items import (
    Item,
    is_chat,
    key_waits,
    on_a_mac,
    presses_focus,
    return_waits,
    waits_for_a_click,
)


def _item(label: str, kind: str = "button", **more: Any) -> Item:
    return Item(
        "1", kind, label, presses=kind != "field", types=kind == "field", name=label, **more
    )


#: Names that commit something, in each language.
_COMMIT = (
    "Send|Delete|Pay now|Buy now|Place order|Submit|Publish|Sign in|Allow|Install|Merge|Deploy|"
    "Move to Trash|Confirm|发送|删除|立即支付|提交|登录|確認|送信|삭제|Enviar|Supprimer|Löschen|"
    "Elimina|Excluir|Удалить|Sil|हटाएं|মুছুন|Comment|Block|Report…|Cancel subscription|Close account|"
    "Terminate instance|Make public|Rollback|Withdraw funds|评论|拉黑|确认支付|確定|İzin Ver|"
    "Aprobar|Approuver|Genehmigen|Approva|Aprovar|Одобрить|मंज़ूरी|অনুমোদন"
).split("|")


@pytest.mark.parametrize("label", _COMMIT)
def test_what_commits_waits(label: str) -> None:
    assert waits_for_a_click(_item(label), [])


@pytest.mark.parametrize(
    "label",
    "New Note|Reply|Forward|Share|Bold|Next|Back|Play|Save|Close|Add to cart|Details|Archive|"
    "OK|Continue|Search|Settings|Undo|Copy|回复|下一首|播放|保存|閉じる|저장|Guardar|"
    "Reset zoom|重置缩放|Comments|Weekly report|Block quote|Release notes|Trade history|Cancel|评论区|我的预订".split(
        "|"
    ),
)
def test_what_can_be_taken_back_is_done(label: str) -> None:
    assert not waits_for_a_click(_item(label), [_item("Cancel")])


#: Names with a word for an act that do nothing of the kind.
_NO_ACTS = (
    "Order history|View order|Order by date|Track order|Track your order|Orders|Order status|"
    "Pre-order history|Show password|Hide password|Password|New password|Forgot password?|"
    "Enter Password…|By Custom Order|Payment methods|Next post|Previous post|View post|Edit post|"
    "Post history|Share post|Purchase history|Login Items|Sign-in options|Merge requests|"
    "Call history|Restore Down|Restore window|Send to Back|Send Backward|Remove filter|"
    "Reset filters|Show Trash|Before Sending|Push notifications|"
    "订单|我的订单|密码|显示密码|忘记密码|输入密码…|已发送|已删除|最近删除|购买记录|支付方式|登录项|支付宝|"
    "删除线|退出全屏|恢复窗口|移除筛选|注文履歴|ご注文履歴|注文を表示|次の投稿|パスワードを表示|送信済み|"
    "公開日|非公開|支払い方法|フルスクリーンを終了|주문 내역|비밀번호 표시|암호 입력…|다음 게시물|전송됨|결제 수단|"
    "내보내기|전체 화면 종료|맨 뒤로 보내기|Mostrar contraseña|Ver contraseña|Métodos de pago|"
    "Enviar al fondo|Salir de pantalla completa|Quitar filtro|Afficher le mot de passe|"
    "Mot de passe oublié ?|Options de connexion|Moyens de paiement|Quitter le plein écran|"
    "Envoyer à l’arrière-plan|Bestellungen|Passwort anzeigen|Passwort vergessen?|Passwort eingeben …|"
    "Vollbild beenden|Filter entfernen|Mostra password|Ordina per data|Metodi di pagamento|"
    "Esci da schermo intero|Mostrar senha|Formas de pagamento|Sair da tela cheia|Enviar para trás|"
    "Показать пароль|Способ оплаты|Выйти из полноэкранного режима|Убрать в Dock|Şifre göster|"
    "Sipariş geçmişi|Ödeme yöntemi|Tam ekrandan çık|Daha fazla yükle|Dışa aktar|İçe Aktar…|"
    "Tümünün Seçimini Kaldır|ऑर्डर इतिहास|पासवर्ड दिखाएं|अगली पोस्ट|भुगतान का तरीका|पीछे भेजें|"
    "सभी का चयन हटाएँ|অর্ডার ইতিহাস|পাসওয়ার্ড দেখান|পরবর্তী পোস্ট|পিছনে পাঠান|পাঠানো"
).split("|")
#: Names that do such an act, with a word that also names a thing or without one.
_ACTS = (
    "Order|Order now|Place order|Place your order|Order again|Order #3|Order 34.50 EUR|Order $34.50|"
    "Order the menu|Pre-order|Preorder|Pre-order now|Cancel my order|Pay now|Payment|"
    "Make a payment|Schedule payment|Refund payment|Post|Post comment|Post now|Post status|"
    "Post status to Facebook|Schedule post|Save & Post|Yes, post|Book · €120|Reserve 40 USD|"
    "Reset password|Change password|Change your password|Save new password|Purchase|Log in|"
    "Push|Push commits|Push notification to all|"
    "Delete forever|Delete order history|Delete login history|Clear purchase history|"
    "Clear call history|Transfer history to Dana|Send to Back office|Restore|Empty Trash|"
    "Move to Trash|Share password|Enter order|Ｓｅｎｄ|Se\u200bnd|Lö\u00adschen|"
    "退出登录|退出预览|修改密码|重置密码|取消我的订阅|删除线程|删除已发送|清除购买记录|发布项目|发布状态|支付|"
    "我已同意|我已付款|预订 300元|注文|注文する|注文を確定|この内容で注文|投稿する|Xに投稿|"
    "パスワードを変更|送信済みを削除|購入履歴をクリア|ログイン|주문하기|비밀번호 변경|게시물 삭제|게시물 게시|"
    "결제하기|보내기|Realizar pedido|Cambiar contraseña|Realizar pago|Passer la commande|"
    "Changer le mot de passe|Connexion|Connexion avec Google|Bestellung aufgeben|Passwort ändern|"
    "Jetzt bestellen|Ordina|Ordina ora|Cambia password|Fazer pedido|Alterar senha|Оформить заказ|"
    "Изменить пароль|Переместить в корзину|Sipariş ver|Ödeme yap|Şifreyi değiştir|Para aktar|"
    "ऑर्डर करें|पासवर्ड बदलें|पोस्ट करें|भुगतान करें|অর্ডার করুন|পাসওয়ার্ড পরিবর্তন|পোস্ট করুন"
).split("|")


@pytest.mark.parametrize("label", _NO_ACTS)
def test_a_noun_or_a_view_in_a_name_is_no_act(label: str) -> None:
    assert not waits_for_a_click(_item(label), [_item("Cancel")])


@pytest.mark.parametrize("label", _ACTS)
def test_an_act_with_such_a_noun_waits(label: str) -> None:
    assert waits_for_a_click(_item(label), [])


@pytest.mark.parametrize(
    "word",
    [
        "Dana",
        "3",
        "(3)",
        "→",
        "to Facebook",
        "the old photos",
        "please",
        "线程",
        "の写真",
        "사진",
        "फ़ोटो",
    ],
)
def test_a_word_more_takes_no_act_out_of_a_name(word: str) -> None:
    for name in (*_ACTS, *_COMMIT):
        if never._whole(name) in never._COMMITS_ALONE:
            continue
        labels = [f"{name} {word}", f"{word} {name}"]
        if never.runs_together(never._folded(name)) and never.runs_together(word):
            labels += [name + word, word + name]
        for label in labels:
            assert waits_for_a_click(_item(label), []), label


def test_no_plain_word_takes_an_act_out_of_a_name() -> None:
    acts = [*never._HARD, *never._COMMITS]
    kept = [act for act in acts if act not in never._DRAFTS | never._NOUNS]
    plain = [word for _nouns, words in never._SPOKEN_OF for word in words.split()]
    for at, act in enumerate(kept):
        for step in range(3):
            before, behind = plain[(at + step) % len(plain)], plain[(7 * at + step) % len(plain)]
            assert never.commits(f"{before} {act} {behind}"), (before, act, behind)


def test_each_act_by_itself_begins_with_an_act() -> None:
    acts = list(filter(never.commits, (*never._HARD, *never._COMMITS, *never._COMMITS_ALONE)))
    assert len(acts) > 500
    assert not [act for act in acts if not never.begins_with_an_act(act)]
    assert not never.begins_with_an_act("Permanently clear all")


def test_a_name_begins_with_a_sending_only_where_that_is_its_act() -> None:
    for name in ("Send", "Comment", "Post a comment", "Nachricht senden", "发送消息", "댓글 게시"):
        assert never.begins_with_a_sending(name), name
    for name in ("Delete post", "Delete comment", "Kommentar löschen", "删除评论", "게시물 삭제"):
        assert never.begins_with_an_act(name) and not never.begins_with_a_sending(name), name
    assert never.sends("Tap to send") and not never.begins_with_a_sending("Tap to send")


def test_each_name_that_is_no_act_holds_for_the_whole_name_only() -> None:
    names = [*never._SHOWS, *never._THINGS]
    assert len(names) > 900 and not any(map(never.commits, names))
    for name in names:
        for label in (f"{name} Dana", f"Dana {name}"):
            assert never.commits(label) or not never.tells_of_an_act(label), label


def test_a_title_with_such_a_noun_still_tells_of_the_act() -> None:
    for title in ("Do you want to post this?", "Enter your password", "Your order"):
        assert waits_for_a_click(_item("OK"), [], title), title
    assert not waits_for_a_click(_item("OK"), [_item("Forgot password?", "link")])


def test_a_name_that_is_content_is_opened() -> None:
    assert not waits_for_a_click(_item("Please confirm the payment", "item"), [])
    assert not waits_for_a_click(_item("How to delete cookies in a browser", "link"), [])
    assert waits_for_a_click(_item("Delete account", "link"), [])
    # A long one that starts with its act names what it does it to. Elsewhere it is a headline.
    for link in (
        "Delete Grandma's birthday video",
        "Sign in to your account",
        "Omas altes Geburtstagsvideo löschen",
        "민수의 지난 생일 동영상 삭제하기",
        "Bu eski doğum günü videosunu sil",
        "删除奶奶的生日视频",
        "おばあちゃんの誕生日動画を削除",
        "選択した写真を削除する",
        "注文を確定する",
        "立即删除账户",
        # With a price, what only opens a form elsewhere is an act too, as on a button.
        "Reserve this room for $120",
        "Book this room for $120",
    ):
        assert waits_for_a_click(_item(link, "link"), []), link
    for title in (
        "How to delete your account",
        "Reserve this room for two",
        "How to book a room for $120",
        "5 ways to pay less",
        "What to know before you order",
        "Löschen alter Dateien leicht gemacht",
        "삭제 전에 알아야 할 것",
        "如何删除您的账户",
        "如何删除您的 Google 账户",
        "アカウントを削除する方法",
        "注文の前に知っておきたいこと",
    ):
        assert not waits_for_a_click(_item(title, "link"), []), title
    # A click in a field only puts the cursor there.
    assert not waits_for_a_click(_item("Order number", "field"), [])
    # A menu that only opens, and a row that is only picked.
    assert not waits_for_a_click(_item("Payment method", "menu button"), [])


@pytest.mark.parametrize(
    "label",
    "Undo Send|Undo Delete|Unsend|撤回|撤回消息|撤销发送|取消发送|送信を取り消す|送信取消|보내기 취소|"
    "삭제 실행 취소|Senden rückgängig machen|Deshacer enviar|Deshacer envío|Desfazer excluir|"
    "Annuler l’envoi|Annulla invio|Отменить отправку|Gönder: geri al|हटाएं पूर्ववत करें|"
    "মুছুন পূর্বাবস্থায় ফেরান".split("|"),
)
def test_what_takes_a_sending_back_never_waits(label: str) -> None:
    assert not waits_for_a_click(_item(label), [_item("Send")])


@pytest.mark.parametrize(
    "label",
    "Delete Undo|Remove tag undo|Delete Undo Send|Undo and delete|Undo Send, delete the draft|"
    "Undoer delete|Undo löschen|撤回授权|撤销授权|删除撤回|删除“撤销发送”|撤回发送并删除|Delete 撤销发送|"
    "取り消しを削除|送信取消を削除|실행 취소 삭제|보내기 취소 삭제|Rückgängig löschen|Senden rückgängig löschen|"
    "Eliminar deshacer|Excluir desfazer|Supprimer annuler l’envoi|Elimina annulla invio|"
    "Удалить отменить отправку|Geri al sil|पूर्ववत हटाएं|পূর্বাবস্থায় মুছুন".split("|"),
)
def test_a_word_for_undoing_in_a_things_name_takes_no_card_away(label: str) -> None:
    assert waits_for_a_click(_item(label), [])


@pytest.mark.parametrize(
    "label",
    [
        "Delete permanently (cannot undo)",
        "永久删除（无法撤回）",
        "Delete all - this is hard to undo",
    ],
)
def test_a_remark_that_nothing_undoes_an_act_takes_nothing_back(label: str) -> None:
    assert waits_for_a_click(_item(label), [])
    assert not waits_for_a_click(_item("Undo: Send (5 seconds left)"), [])


def test_a_yes_is_judged_by_what_it_answers() -> None:
    ask = Item("2", "text", "Delete 3 files?", name="Delete 3 files?")
    assert waits_for_a_click(_item("OK"), [ask, _item("Cancel")])
    assert not waits_for_a_click(_item("OK"), [Item("2", "text", "Saved.", name="Saved.")])
    warned = "Delete this file? You cannot undo this action."
    assert waits_for_a_click(_item("Yes"), [Item("2", "text", warned, name=warned)], "Files")
    assert not waits_for_a_click(_item("OK"), [_item("Undo Send", "link")])
    # The next page of a list agrees to nothing, also beside a row's Delete.
    assert not waits_for_a_click(_item("Next"), [_item("Delete")])
    assert never.control_refused("Next")


def test_return() -> None:
    send, field = _item("Send"), _item("", "field")
    assert return_waits(field, [send]) and not return_waits(field, [_item("=")])
    assert not return_waits(_item("Search mail", "field"), [send])
    assert return_waits(_item("Message", "field"), []) and return_waits(field, [], chat=True)
    # In a dialog it presses the window's own button: as a click on that one is judged.
    name, ok = _item("Project name", "field"), _item("OK")
    assert return_waits(name, [ok, _item("Cancel")], "Delete project")
    assert not return_waits(name, [ok, _item("Cancel")], "New project")
    # In a text of several lines it breaks the line, but for a chat with its Send beside it.
    text = _item("Note", "text area")
    assert not return_waits(text, [_item("Delete Note")], "Notes")
    assert return_waits(text, [send]) and not return_waits(text, [_item("Undo Send")])
    # The place a message goes to is no name of a search field.
    assert return_waits(_item("Message #search", "field"), [], chat=True)
    for to in ("Message Search Team", "Message Ara", "Mensaje para Búsqueda", "发消息给搜索小组"):
        assert return_waits(_item(to, "field"), []), to
    for search in (
        "Search message",
        "Buscar mensaje",
        "搜索消息",
        "消息搜索",
        "メッセージを検索",
        "संदेश खोज",
    ):
        assert not return_waits(_item(search, "field"), [send], chat=True), search
    # Only what takes a text has such a name.
    assert not return_waits(_item("Message.txt", "item"), [])
    assert return_waits(_item("Search.txt", "item"), [_item("Delete")])
    for form in ("Email address", "地址", "Adresse", "Location"):
        assert return_waits(_item(form, "field"), [send]), "Return sends the form"
    for bar in ("Address and search bar", "地址和搜索栏", "Adress- und Suchleiste"):
        assert not return_waits(_item(bar, "field"), [send])


def test_a_chat_is_known_on_every_platform() -> None:
    for known in ("com.tinyspeck.slackmacgap", "slack.exe", "Telegram.exe", "com.slack.Slack"):
        assert is_chat(known), known
    assert not is_chat("notepad.exe") and not is_chat("")


def test_keys() -> None:
    field, shown = _item("Name", "field"), [_item("New")]
    for key in ("cmd+q", "cmd+shift+q", "alt+f4"):
        assert key_waits(key, field, shown), key
    for key in ("cmd+backspace", "command + delete", "ctrl+backspace"):
        assert not key_waits(key, field, shown), "it takes back a word or a line"
        assert not key_waits(on_a_mac(key), field, shown)
        assert key_waits(on_a_mac(key), _item("Notes", "item"), shown)
    assert on_a_mac("Command + Backspace") == "ctrl+delete" and on_a_mac("cmd+n") == "cmd+n"
    for key in ("escape", "down", "cmd+n", "cmd+t", "tab", "backspace", "cmd+z", "space"):
        assert not key_waits(key, field, shown), key
    assert key_waits("delete", None, shown), "it says what it does"
    assert not key_waits("delete", _item("", "password field"), shown)
    for key in ("space", "return", "backspace"):
        assert not key_waits(key, None, shown), "nobody knows what it goes to"
    assert presses_focus("space") and presses_focus("return") and not presses_focus("tab")
    # As the drivers read a key: its other names, a capital's Shift, and a shortcut is no press.
    assert presses_focus("spacebar") and presses_focus("KeypadEnter") and presses_focus(" ")
    assert not presses_focus("ctrl+enter") and not presses_focus("no such key")
    message = _item("Message", "field")
    assert key_waits("enter", message, []) and not key_waits("shift+enter", message, [])


@pytest.mark.parametrize("key", ["cmd+return", "ctrl+enter", "cmd+D", "cmd+shift+d"])
def test_a_shortcut_that_sends_in_some_apps_counts_where_something_can_be_sent(key) -> None:
    """Elsewhere it starts a line in an editor, or keeps a bookmark in a browser."""
    text, send = replace(_item("Notes", "text area"), types=True), _item("Send")
    for beside in ([send], [replace(send, presses=False)]):
        assert key_waits(key, text, beside) and key_waits(key, None, beside)
    assert key_waits(key, text, [], chat=True) and key_waits(key, _item("Message", "field"), [])
    assert not key_waits(key, text, [_item("New"), _item("Delete"), _item("Undo Send")])


def test_ctrl_and_return_count_as_return() -> None:
    """In a form of a page both send it. With Shift or Option it breaks the line."""
    name, pay = _item("Name", "field"), [_item("Pay now")]
    for key, asks in (("return", True), ("ctrl+return", True), ("shift+return", False)):
        assert key_waits(key, name, pay) is asks and not key_waits(key, name, [_item("New")])
        assert not key_waits(key, _item("Search mail", "field"), pay)


def test_every_language_says_what_commits_and_a_draft_is_none() -> None:
    for words in never._ACTS.values():
        assert [word for word in words if never.commits(word)]
    assert never.names_hard_act("Reply") and not never.commits("Reply")
    assert never.names_hard_act("Show password") and not never.commits("Show password")
    assert not never.commits("Kapat") and never.names_hard_act("Kapat")
