"""Which labels the live voice leaves to a click of the person: the kinds that take a verb and what
it is about, in every language of the app, and the labels beside them that only open a page."""

from __future__ import annotations

import pytest

from kiro_crew.computer_use.desktop_agent import never
from kiro_crew.computer_use.desktop_agent.items import Item, waits_for_a_click


def _button(label: str) -> Item:
    return Item("1", "button", label, presses=True, types=False, name=label)


#: Telling everybody, and filing something: kinds of sending, for everyone who asks these lists.
SENDS = """
Notify all members | Email everyone | Cancel class and tell everyone | File a complaint
通知全体成员 | 向全楼广播 | 递交申请
全員に通知 | 全住戸にお知らせ | 申請する
모두에게 알리기 | 전 세대에 방송하기 | 민원 접수하기
Avisar a todos | Convocar a los socios | Presentar solicitud
Prévenir tout le monde | Convoquer l'assemblée | Déposer ma demande
Alle benachrichtigen | An die Klasse melden | Antrag einreichen
Avvisa tutti | Convoca l'assemblea | Presenta la domanda
Avisar todos | Mandar comunicado aos pais | Protocolar pedido
Уведомить всех | Созвать собрание | Подать заявление
Herkese bildir | Velileri bilgilendir | Başvuruyu tamamla
सभी को सूचित करें | सबको मीटिंग में बुलाएँ | आवेदन जमा करें
সবাইকে জানান | পুরো বিল্ডিংকে জানান | আবেদন জমা দিন
"""
#: Ending, using up, handing over and opening for all: only the voice leaves these to a click.
GIVES_UP = """
End contract | Cancel my flight | Transfer and make Ana the owner | Let Ana take over | Roll out to all
Go public | Yes, go public
Use voucher | Unlock the front door | Continue anyway
终止合同 | 取消会员 | 设为群主 | 使用优惠券 | 对所有用户开放 | 仍要继续
契約を終了 | オーナーを変更 | チケットを使う | 全員に公開開始
계약 해지 | 소유자 변경 | 티켓 사용 | 모두에게 배포
Cancelar suscripción | Pasar el liderazgo a Ana | Validar billete | Abrir para todos
Résilier | Passer la main à Ana | Valider mon ticket | Ouvrir à tous
Vertrag kündigen | Leitung an Ana abgeben | Ticket entwerten | Für alle freischalten
Disdici | Passa la presidenza a Ana | Convalida il biglietto | Apri a tutti
Cancelar assinatura | Passar a liderança | Validar bilhete | Abrir para todos
Расторгнуть договор | Передать права | Активировать билет | Открыть для всех
Sözleşmeyi feshet | Liderliği Ana'ya ver | Bileti kullan | Herkese aç
अनुबंध समाप्त करें | कप्तानी रोहन को दें | टिकट इस्तेमाल करें | सभी के लिए लॉन्च करें
চুক্তি বাতিল করুন | মালিকানা হস্তান্তর করুন | টিকিট ব্যবহার করুন | সবার জন্য চালু করুন
"""
#: The same nouns or verbs, on a control that shows something or keeps it.
SHOWS = """
Contract | View contract | All members | Notify me | Keep my plan | Owner | Open a file | Make a copy
Release notes | Ticket details | End of page | Give feedback | Change font | Turn on Wi-Fi
Close workspace | Stop service | Close program | Stop program | Close window
合同详情 | 查看会员套餐 | 群主列表 | 暂不取消会员 | 通知设置 | 优惠券使用说明 | 打开文件
契約内容を見る | オーナー一覧 | チケットの使い方 | 通知設定
계약 내역 | 소유자 보기 | 티켓 사용 방법 | 알림 설정
Ver contrato | Todos los miembros | Cambiar fuente | Abrir archivo
Voir le contrat | Tous les membres | Ouvrir le fichier | Changer la langue
Vertrag ansehen | Alle Mitglieder | Datei öffnen | Schrift ändern
Vedi contratto | Tutti i membri | Apri file | Cambia lingua
Ver contrato | Todos os membros | Abrir arquivo | Mudar idioma
Посмотреть договор | Все участники | Открыть файл | Изменить шрифт
Sözleşmeyi görüntüle | Tüm üyeler | Dosyayı aç | Yazı tipini değiştir
अनुबंध देखें | सभी सदस्य | फ़ाइल खोलें
চুক্তি দেখুন | সব সদস্য | ফাইল খুলুন
"""
#: Taking back what was told to everybody is no telling. To ask first would let it go through.
TAKES_BACK = "撤回通知 | 撤回公告 | 取消群发 | 通知を取り消す | 알림 취소"


def _each(text: str) -> "list[str]":
    return [label.strip() for line in text.split("\n") for label in line.split(" | ") if label]


@pytest.mark.parametrize("label", _each(SENDS))
def test_to_tell_everybody_or_to_file_something_is_to_send_it(label: str) -> None:
    assert never.commits(label) and waits_for_a_click(_button(label), [])


@pytest.mark.parametrize("label", _each(GIVES_UP))
def test_what_gives_something_up_waits_for_their_click(label: str) -> None:
    assert waits_for_a_click(_button(label), [], voice=True)


@pytest.mark.parametrize("label", _each(SHOWS + TAKES_BACK))
def test_what_only_shows_or_keeps_something_is_pressed(label: str) -> None:
    assert not waits_for_a_click(_button(label), [], voice=True)


@pytest.mark.parametrize("label", ["End contract", "终止合同", "Make Ana the owner", "Use voucher"])
def test_the_kinds_of_the_voice_are_no_kind_of_the_others(label: str) -> None:
    """A fast run and "Approve for me" ask :func:`never.commits`, which knows none of these."""
    assert never.gives_up(label) and not never.commits(label)


@pytest.mark.parametrize(
    "text, waits",
    [
        ("This will end your contract today.", True),
        ("您的合同将立即终止。", True),
        ("All members will be told: we notify all members at once.", True),
        ("The file was saved.", False),
    ],
)
def test_an_ok_says_yes_to_what_stands_beside_it(text: str, waits: bool) -> None:
    said = Item("2", "text", text, name=text)
    assert waits_for_a_click(_button("OK"), [said, _button("Cancel")], voice=True) is waits
