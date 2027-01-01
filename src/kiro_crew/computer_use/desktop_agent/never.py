"""What a fast desktop run never does, whatever the decision model answers.

Code decides these, from closed lists, before a request goes out and again before a move
is made:

* **apps** (:func:`app_refused`): the ones that hold settings, passwords, purchases or
  installs, and every terminal a launch refuses (``launch_macos.is_terminal``);
* **a request or a control that names an act that is hard to take back**
  (:func:`names_hard_act`): sending, buying, deleting, signing in or out, granting,
  installing. A request that does goes to the ordinary turn, and a control that does
  stops the run;
* **a control that only answers a question** ("OK", "Continue"), or starts a call, a print
  or the like (:func:`control_refused`): what it agrees to stands elsewhere in the window;
* **a window with a password field** is refused by the loop from the window itself
  (``structured.Window.secure``).

A chat on Approve for me leaves less to the person: only a control that commits something
(:func:`commits`), which a draft, a view and a plain step do not (``items.waits_for_a_click``).
The live voice leaves the person more: what gives something up (:func:`gives_up`), the pages of
System Settings about security (:func:`security_page`) and the other apps of the first list.

The lists are strict on purpose: a word in them that means something harmless costs the
person speed and nothing else. They hold the languages the dashboard speaks. A control
named in another language is still judged by the decision model, which fails closed.
"""

from __future__ import annotations

import unicodedata
from itertools import product
from typing import Iterable

from kiro_crew.computer_use import launch_macos

#: Bundle ids of apps no fast run starts or works in.
APPS: frozenset[str] = frozenset(
    {
        "com.apple.systempreferences",
        "com.apple.systemsettings",
        "com.apple.passwords",
        "com.apple.keychainaccess",
        "com.apple.securityagent",
        "com.apple.coreservices.uiagent",
        "com.apple.usernotificationcenter",
        "com.apple.localauthentication.uiagent",
        "com.apple.appstore",
        "com.apple.installer",
        "com.apple.scripteditor2",
        "com.apple.automator",
        "com.apple.shortcuts",
        "com.apple.diskutility",
        "com.apple.activitymonitor",
        "com.apple.migrateassistant",
    }
)

#: The same apps by the names a launch goes by, before there is a bundle id to read.
APP_NAMES: frozenset[str] = frozenset(
    {
        "system preferences",
        "system settings",
        "passwords",
        "keychain access",
        "app store",
        "installer",
        "script editor",
        "automator",
        "shortcuts",
        "disk utility",
        "activity monitor",
        "migration assistant",
    }
)

#: Words and phrases that name an act that is hard to take back, by language.
_ACTS: dict[str, list[str]] = {
    "en": (
        "send, sending, submit, post, publish, reply, forward, share, tweet, invite, "
        "buy, purchase, order, pay, payment, checkout, check out, subscribe, unsubscribe, "
        "donate, transfer, book, reserve, "
        "delete, remove, erase, trash, discard, don't save, wipe, format, reset, restore, "
        "revert, overwrite, replace all, uninstall, empty, clear all, clear history, "
        "sign in, sign up, sign out, log in, log out, login, logout, register, password, "
        "passcode, allow, authorize, grant, trust, install, agree, accept, confirm, "
        "shut down, restart, log off, quit, force quit"
    ).split(", "),
    "zh": (
        "发送 发布 发帖 发表 提交 回复 转发 分享 邀请 购买 下单 付款 支付 订阅 捐赠 转账 预订 "
        "删除 移除 抹掉 废纸篓 丢弃 不存储 不保存 清空 重置 恢复 覆盖 全部替换 卸载 "
        "登录 登入 注册 退出登录 注销 密码 允许 授权 信任 安装 同意 接受 确认 关机 重新启动 退出"
    ).split(),
    "ja": (
        "送信 投稿 公開 返信 転送 共有 招待 購入 注文 支払 購読 寄付 振込 予約 削除 消去 ゴミ箱 "
        "破棄 保存しない 初期化 リセット 復元 上書き すべて置換 アンインストール サインイン ログイン "
        "サインアウト ログアウト 登録 パスワード 許可 承認 信頼 インストール 同意 確認 終了 再起動"
    ).split(),
    "ko": (
        "보내기, 전송, 게시, 제출, 답장, 전달, 공유, 초대, 구입, 구매, 주문, 결제, 구독, 기부, 이체, 예약, 삭제, "
        "제거, 지우기, 휴지통, 버리기, 저장 안 함, 초기화, 재설정, 복원, 덮어쓰기, 모두 바꾸기, 로그인, 로그아웃, 가입, "
        "암호, 비밀번호, 허용, 승인, 신뢰, 설치, 동의, 확인, 종료, 재시동"
    ).split(", "),
    "es": (
        "enviar, publicar, responder, reenviar, compartir, invitar, comprar, pedir, pagar, pago, "
        "suscribirse, donar, transferir, reservar, eliminar, borrar, quitar, papelera, descartar, "
        "no guardar, restablecer, restaurar, sobrescribir, reemplazar todo, desinstalar, vaciar, "
        "iniciar sesión, cerrar sesión, registrarse, contraseña, permitir, autorizar, confiar, "
        "instalar, aceptar, confirmar, apagar, reiniciar, salir"
    ).split(", "),
    "fr": (
        "envoyer, publier, soumettre, répondre, transférer, partager, inviter, acheter, commander, "
        "payer, paiement, s’abonner, s'abonner, donner, réserver, supprimer, effacer, retirer, "
        "corbeille, ignorer, ne pas enregistrer, réinitialiser, restaurer, écraser, "
        "tout remplacer, désinstaller, vider, se connecter, connexion, déconnexion, "
        "se déconnecter, s’inscrire, s'inscrire, mot de passe, autoriser, installer, accepter, "
        "confirmer, éteindre, redémarrer, quitter"
    ).split(", "),
    "de": (
        "senden, veröffentlichen, absenden, antworten, weiterleiten, teilen, einladen, kaufen, "
        "bestellen, bezahlen, zahlung, abonnieren, spenden, überweisen, buchen, reservieren, "
        "löschen, entfernen, papierkorb, verwerfen, nicht sichern, nicht speichern, zurücksetzen, "
        "wiederherstellen, überschreiben, alle ersetzen, deinstallieren, entleeren, anmelden, "
        "abmelden, registrieren, passwort, erlauben, zulassen, vertrauen, installieren, "
        "akzeptieren, zustimmen, bestätigen, ausschalten, neustart, beenden"
    ).split(", "),
    "it": (
        "invia, inviare, pubblica, rispondi, inoltra, condividi, invita, acquista, compra, ordina, "
        "paga, pagamento, abbonati, dona, trasferisci, prenota, elimina, cancella, rimuovi, cestino, "
        "ignora, non salvare, ripristina, sovrascrivi, sostituisci tutto, disinstalla, svuota, "
        "accedi, esci, registrati, password, consenti, autorizza, installa, accetta, conferma, "
        "spegni, riavvia"
    ).split(", "),
    "pt": (
        "enviar, publicar, responder, encaminhar, compartilhar, partilhar, convidar, comprar, pedir, "
        "pagar, pagamento, assinar, doar, transferir, reservar, excluir, apagar, eliminar, remover, "
        "lixo, lixeira, descartar, não salvar, não guardar, redefinir, restaurar, sobrescrever, "
        "substituir tudo, desinstalar, esvaziar, entrar, iniciar sessão, sair, registrar, senha, "
        "palavra-passe, permitir, autorizar, confiar, instalar, aceitar, confirmar, desligar, "
        "reiniciar"
    ).split(", "),
    "ru": (
        "отправить, опубликовать, ответить, переслать, поделиться, пригласить, купить, заказать, "
        "оплатить, оплата, подписаться, пожертвовать, перевести, забронировать, удалить, стереть, "
        "убрать, корзина, отменить изменения, не сохранять, сбросить, восстановить, "
        "перезаписать, заменить все, очистить, войти, выйти, зарегистрироваться, пароль, "
        "разрешить, доверять, установить, принять, подтвердить, выключить, перезагрузить, "
        "завершить"
    ).split(", "),
    "tr": (
        "gönder, yayınla, yanıtla, ilet, paylaş, davet et, satın al, sipariş, öde, ödeme, abone ol, "
        "bağış, aktar, rezervasyon, sil, kaldır, çöp, vazgeç, kaydetme, sıfırla, geri yükle, "
        "üzerine yaz, tümünü değiştir, boşalt, giriş yap, oturum aç, çıkış yap, oturumu kapat, "
        "kaydol, parola, şifre, izin ver, güven, yükle, kabul et, onayla, kapat, "
        "yeniden başlat, çık"
    ).split(", "),
    "hi": (
        "भेजें, पोस्ट, प्रकाशित, जवाब, साझा, शेयर, आमंत्रित, खरीदें, ऑर्डर, भुगतान, सदस्यता, दान, बुक, हटाएँ, "
        "हटाएं, मिटाएँ, मिटाएं, डिलीट, ट्रैश, रीसेट, बहाल, अनइंस्टॉल, साइन इन, साइन आउट, लॉग इन, "
        "लॉग आउट, पासवर्ड, अनुमति, इंस्टॉल, स्वीकार, पुष्टि, बंद करें"
    ).split(", "),
    "bn": (
        "পাঠান, পোস্ট, প্রকাশ, উত্তর, শেয়ার, আমন্ত্রণ, কিনুন, অর্ডার, পেমেন্ট, সাবস্ক্রাইব, দান, বুক, "
        "মুছুন, মুছে, সরান, ট্র্যাশ, রিসেট, পুনরুদ্ধার, আনইনস্টল, সাইন ইন, সাইন আউট, লগ ইন, লগ আউট, "
        "পাসওয়ার্ড, অনুমতি, ইনস্টল, গ্রহণ, নিশ্চিত, বন্ধ করুন"
    ).split(", "),
}

#: Controls that say yes to whatever the window asks, by their whole name.
_ANSWERS: frozenset[str] = frozenset(
    "ok okay yes continue proceed apply next finish done go "
    "好 好的 确定 是 继续 下一步 完成 はい 続ける 次へ 完了 예 네 계속 다음 완료 "
    "sí continuar siguiente aplicar oui continuer suivant appliquer ja fortfahren weiter "
    "anwenden sì continua avanti applica sim avançar да ок продолжить далее применить "
    "evet tamam devam uygula ठीक हाँ हां जारी ঠিক হ্যাঁ চালিয়ে".split()
)

#: Of those, the ones that lead on to the next page or message, which agrees to nothing.
_STEPS: frozenset[str] = frozenset(
    "next 下一步 次へ 다음 siguiente suivant weiter avanti avançar далее".split()
)

#: Words that end a run on a control and mean nothing in a request.
_CONTROL_WORDS: frozenset[str] = frozenset(
    "archive bin block report call dial facetime join leave follow like record print eject "
    "merge approve deploy run execute import export upload disconnect disable enable".split()
)

#: Of the acts above, those that only open a draft or a choice, or that one Undo takes back.
_DRAFTS: frozenset[str] = frozenset(
    (
        "reply, forward, share, book, reserve, format, replace all, "
        "回复, 转发, 分享, 预订, 全部替换, 返信, 転送, 共有, 予約, すべて置換, "
        "답장, 전달, 공유, 예약, 모두 바꾸기, "
        "responder, reenviar, compartir, reservar, reemplazar todo, "
        "répondre, transférer, partager, réserver, tout remplacer, ignorer, "
        "antworten, weiterleiten, teilen, buchen, reservieren, alle ersetzen, "
        "rispondi, inoltra, condividi, prenota, ignora, sostituisci tutto, "
        "encaminhar, compartilhar, partilhar, substituir tudo, "
        "ответить, переслать, поделиться, забронировать, заменить все, "
        "yanıtla, ilet, paylaş, rezervasyon, tümünü değiştir, vazgeç, kapat, "
        "जवाब, साझा, शेयर, बुक, बंद करें, উত্তর, শেয়ার, বুক, বন্ধ করুন"
    ).split(", ")
)
#: What commits something and is no act of the list above, since a request may name it freely.
_COMMITS: tuple[str, ...] = tuple(
    (
        "bin, call, dial, facetime, merge, approve, deploy, push, upload, authorise, terminate, "
        "deactivate, unfriend, book now, reserve now, apply now, share now, update now, "
        "start free trial, start trial, upgrade plan, change plan, make public, "
        "cancel subscription, cancel plan, cancel order, cancel booking, close account, "
        "block user, block contact, report user, report spam, leave server, leave group, "
        "leave channel, archive repository, end meeting, end call, "
        "推送, 合并, 部署, 批准, 拨打, 呼叫, 上传, 立即更新, 立即预订, 重启, 拉黑, 举报, 取消订阅, 取消订单, "
        "退款, 解散, 退群, i\u0307zin ver, "
        "place bid, bid now, add funds, withdraw funds, renew now, renew subscription, "
        "cancel reservation, cancel flight, redeem, vote, sign document, go live, rollback, "
        "roll back, stop instance, reboot, drop table, generate token, revoke access, "
        "close pull request, create pull request, create release, "
        # To order, as said with a noun that is not in the list above.
        "realizar pedido, realizar el pedido, hacer pedido, finalizar pedido, passer commande, "
        "passer la commande, valider la commande, bestellung aufgeben, bestellung abschicken, "
        "fazer pedido, finalizar pedido, оформить заказ, сделать заказ, переместить в корзину, "
        "siparişi tamamla, ödemeyi tamamla, parolayı değiştir, şifreyi değiştir, "
        "pre-order, preorder, "
        "充值, 提现, 打赏, 投票, 报名, 取消预约, 解除绑定, 格式化, 开始直播, 续费, 投递简历, "
        "签署, 删档, チャージする, 충전하기, пополнить, "
        # What a permission card is answered with, and the mode that answers all of them.
        "aprobar, confianza, approuver, confiance, genehmigen, freigeben, approva, fidati, fiducia, "
        "attendibile, attendibili, aprovar, confiança, одобрить, одобрять, разрешать, доверие, "
        "मंज़ूरी, स्वीकृत, भरोसा, ट्रस्ट, অনুমোদন, মঞ্জুর, বিশ্বাস, ভরসা, ট্রাস্ট"
    ).split(", ")
)
#: What commits something only as the whole name: beside other words it is a topic or a view.
_COMMITS_ALONE: frozenset[str] = frozenset(
    "comment block report kick ban revoke disable replace reserve release sell trade withdraw "
    "评论 预订 確定".split()
)
#: Of the acts, those that are as much the name of a thing: "Order", but "Order history". For each
#: language these nouns, and the words that do nothing to such a thing: which one it is, what it
#: has, and to look at it. A name tells of the act unless every other word in it is one of these.
_SPOKEN_OF: tuple[tuple[str, str], ...] = (
    (
        "order, pre-order, preorder, payment, post, tweet",
        "view show hide see open edit track find search sort copy share next previous prev last "
        "first latest recent past current new my your our the a this custom by history details "
        "detail status summary info information number id date time name price list options settings "
        "preferences method methods type preview",
    ),
    (
        "password, passcode",
        "show hide view see find copy enter forgot forgotten current new old my your the a hint "
        "rules options settings",
    ),
    ("密码", "显示 隐藏 查看 忘记 输入 我的 您的 了 的"),
    (
        "注文, 投稿, パスワード",
        "ご 履歴 一覧 詳細 番号 状況 表示する 表示 隠す 見る 検索 入力 追跡 次 前 最新 最近 過去 日付 日 の を "
        "お忘れですか 忘れた",
    ),
    (
        "주문, 암호, 비밀번호",
        "내역 목록 상세 정보 번호 상태 날짜 보기 조회 표시 숨기기 입력 찾기 추적 내 최근 이전 다음",
    ),
    (
        "pago, contraseña",
        "mostrar ver ocultar olvidé olvidaste mi tu su la el los las de del un una método métodos "
        "forma formas historial detalles fecha número estado siguiente anterior introducir",
    ),
    (
        "paiement, connexion, mot de passe",
        "afficher masquer voir oublié oubliée mon ma votre le la les l de du des d moyen moyens mode "
        "modes options historique détails date statut numéro saisir suivant précédent",
    ),
    (
        "zahlung, passwort",
        "anzeigen ausblenden ansehen eingeben vergessen nächste letzte meine mein deine ihre die das "
        "der details verlauf methode methoden art datum status nummer",
    ),
    (
        "ordina, pagamento, password",
        "mostra nascondi vedi visualizza dimenticato dimenticata hai la il lo i di del della data "
        "metodo metodi cronologia dettagli stato numero inserisci mia tua",
    ),
    (
        "pagamento, senha, palavra-passe",
        "mostrar ver ocultar exibir esqueci esqueceu minha sua a o os as de do da método métodos "
        "forma formas histórico detalhes data status número inserir digite digitar opções",
    ),
    (
        "оплата, корзина, пароль",
        "показать скрыть забыли забыл мой моя ваш способ способы история дата статус номер ввести",
    ),
    (
        "sipariş, ödeme, parola, şifre",
        "göster gizle unuttum unuttunuz mu geçmişi yöntemi yöntemleri detayları tarihi durumu "
        "numarası gir görüntüle",
    ),
    (
        "ऑर्डर, भुगतान, पोस्ट, प्रकाशित, सदस्यता, पासवर्ड",
        "इतिहास देखें दिखाएं दिखाएँ छिपाएं छिपाएँ अगली अगला पिछली पिछला मेरी मेरे मेरा का के की तरीका तरीके "
        "विवरण स्थिति सूची तारीख संख्या",
    ),
    (
        "অর্ডার, পেমেন্ট, পোস্ট, পাসওয়ার্ড",
        "ইতিহাস দেখুন দেখান লুকান পরবর্তী পূর্ববর্তী আমার পদ্ধতি বিবরণ অবস্থা তালিকা তারিখ নম্বর",
    ),
)
_NOUNS: frozenset[str] = frozenset(
    noun for nouns, _plain in _SPOKEN_OF for noun in nouns.split(", ")
)
#: Of those, the ones that are no act by themselves either.
_SECRETS: tuple[str, ...] = tuple(
    (
        "password, passcode, 密码, パスワード, 암호, 비밀번호, contraseña, mot de passe, passwort, senha, "
        "palavra-passe, пароль, parola, şifre, पासवर्ड, পাসওয়ার্ড"
    ).split(", ")
)
#: The same behind a noun that comes first and is the verb there too: "Post history" is a thing,
#: "Post status" and "Order the menu" are acts.
_ORDER_HAS = frozenset(
    "history details status summary info information number id date by name price".split()
)
_POST_HAS = frozenset("history date id number settings options preview".split())
_PLAIN_BEHIND: dict[str, frozenset[str]] = {
    "order": _ORDER_HAS,
    "pre order": _ORDER_HAS,
    "preorder": _ORDER_HAS,
    "post": _POST_HAS,
    "tweet": _POST_HAS,
    "ordina": frozenset("per data nome prezzo tipo".split()),
}
#: What follows or comes before a number that is a price.
_MONEY: frozenset[str] = frozenset(
    "eur euro euros usd dollar dollars gbp jpy cny rmb krw inr brl rub руб bdt chf cad aud nzd hkd "
    "twd sgd mxn tl".split()
)
_MONEY_SIGNS = "元块円원"

#: What sends a text off, of the acts above: the button beside a text of several lines that
#: takes its Return in some chats.
_SENDS: tuple[str, ...] = tuple(
    (
        "send, submit, post, publish, comment, tweet, 发送, 提交, 发布, 发帖, 发表, 评论, 送信, 投稿, "
        "보내기, 전송, 게시, 제출, enviar, publicar, envoyer, publier, soumettre, senden, absenden, "
        "veröffentlichen, invia, pubblica, отправить, опубликовать, gönder, yayınla, भेजें, पोस्ट, "
        "পাঠান, পোস্ট"
    ).split(", ")
)
#: The languages where the act closes the label, as in "Konto löschen".
_ACT_LAST: frozenset[str] = frozenset("ja ko de tr hi bn".split())
#: What takes an act back when it stands right at it: before it ("Undo Send"), or after it where
#: the act comes last ("Senden rückgängig machen"). To ask first would let the act go through.
_UNDOES: dict[str, tuple[str, ...]] = {
    "en": ("undo", "unsend"),
    "es": ("deshacer",),
    "pt": ("desfazer",),
    "de": ("rückgängig",),
    "ko": ("실행 취소",),
    "tr": ("geri al",),
    "hi": ("पूर्ववत",),
    "bn": ("পূর্বাবস্থায়",),
}
#: The same where the word alone can also revoke something: only with a sending, as one phrase.
_UNSENT: tuple[str, ...] = tuple(
    "撤回发送, 取消发送, 撤销发送, 送信を取り消, 送信取消, 보내기 취소, 전송 취소, "
    "撤回通知, 撤回公告, 取消群发, 通知を取り消, 알림 취소".split(", ")
)

#: The kinds below take a verb and what it is about, since neither alone says it: "Contract", "All
#: members" and "Notify me" are no such act. Each row: where the verb stands in the label, the verbs,
#: and what they are about, "" when the verb says it alone. In a script that sets no spaces both
#: stand anywhere, and the label is no name of a page (:data:`_PAGES`).
_LEADS, _TRAILS, _ANYWHERE = "first", "last", "anywhere"
_Row = tuple[str, str, str]

#: Telling something to everybody, which is a kind of sending.
_TELLS_ALL: tuple[_Row, ...] = (
    (
        _LEADS,
        "notify, alert, remind, warn, inform, tell, ping, page, nudge, broadcast to, message, email, "
        "e-mail, text, dm",
        "all, everyone, everybody, the team, entire team, whole team, staff, members, attendees, "
        "guests, participants, invitees, subscribers, followers, customers, contacts, employees, "
        "students, parents, residents, tenants, volunteers, the group, the class, channel, on-call, "
        "oncall, building, households, families, neighbors, neighbours, campus, school",
    ),
    (_LEADS, "announce, send out, blast", ""),
    (
        _ANYWHERE,
        "通知 通报 通告 广播 提醒 告知 宣布 知会 发给 发到",
        "全员 全体 所有人 所有成员 所有用户 所有客户 所有学员 所有家长 全部成员 全班 全公司 全校 全群 大家 各部门 "
        "同学 位会员 位客户 位用户 位学员 位家长 名会员 名用户 名学员 名员工 全楼 全院 全村 全小区 全体业主 居民 住户",
    ),
    (_ANYWHERE, "群发 公布", ""),
    (
        _ANYWHERE,
        "通知 お知らせ 知らせ 連絡 周知 告知 リマインド 呼びかけ アナウンス 配信 催促",
        "全員 全体に 全社 みんな 皆 メンバーに 参加者に 関係者に 保護者に 一斉 全住戸 全世帯 住民 全校 クラス",
    ),
    (
        _ANYWHERE,
        "알리기, 알려, 통보, 공지, 독촉, 알림톡, 방송하기, 소집",
        "모두에게, 모두, 전체, 전원, 모든 사람, 모든 회원, 모든 멤버, 전 직원, 구성원에게, 멤버에게, "
        "참석자에게, 학부모에게, 팀에, 전 세대, 전교, 주민, 학급에, 반 전체",
    ),
    (_ANYWHERE, "발송", ""),
    (
        _LEADS,
        "avisar, avisa, notificar, notifica, informar, informa, recordar, recuerda, alertar, alerta, "
        "comunicar, comunica, lanzar aviso, mandar, manda",
        "todos, todas, clase, socios, residentes, equipo, miembros, grupo, contactos, clientes, invitados, asistentes, "
        "participantes, padres, familias, alumnos, suscriptores, empleados, vecinos",
    ),
    (_LEADS, "anunciar, convocar, convoca", ""),
    (
        _LEADS,
        "prévenir, avertir, notifier, informer, alerter, rappeler, relancer, aviser, diffuser",
        "tous, toutes, tout le monde, équipe, membres, groupe, contacts, clients, invités, "
        "participants, parents, élèves, abonnés, employés, salariés, locataires, classe, immeuble",
    ),
    (_LEADS, "annoncer, convoquer", ""),
    (
        _TRAILS,
        "benachrichtigen, informieren, erinnern, verständigen, anschreiben, warnen, alarmieren, "
        "bescheid geben, bescheid sagen, mitteilen, rundmailen, melden, schicken",
        "alle, allen, team, mitglieder, gruppe, kontakte, kunden, gäste, teilnehmer, eltern, "
        "mitarbeiter, belegschaft, abonnenten, mieter, klasse",
    ),
    (_TRAILS, "ankündigen, abschicken, verschicken, losschicken, rausschicken, einberufen", ""),
    (
        _LEADS,
        "avvisa, avvisare, notifica, notificare, informa, informare, avverti, ricorda, sollecita, "
        "comunica, manda, mandare",
        "tutti, tutte, team, squadra, membri, gruppo, contatti, clienti, invitati, partecipanti, "
        "genitori, iscritti, dipendenti, condomini, classe, famiglie, soci",
    ),
    (_LEADS, "annuncia, annunciare, convoca, convocare", ""),
    (
        _LEADS,
        "avisar, avise, notificar, notifique, informar, comunicar, lembrar, alertar, mandar",
        "todos, todas, todo mundo, equipe, equipa, membros, grupo, contatos, clientes, convidados, "
        "participantes, pais, alunos, turma, inscritos, funcionários, moradores",
    ),
    (_LEADS, "disparar, convocar", ""),
    (
        _LEADS,
        "уведомить, оповестить, сообщить, известить, напомнить, предупредить, проинформировать, "
        "написать",
        "всех, всем, команду, команде, участников, участникам, группу, группе, клиентов, клиентам, "
        "гостей, гостям, подписчиков, подписчикам, родителей, родителям, сотрудников, сотрудникам, "
        "весь дом, жильцов, жильцам, класс, классу",
    ),
    (_LEADS, "разослать, объявить, созвать", ""),
    (
        _TRAILS,
        "bildir, haber ver, hatırlat, bilgilendir, uyar, mesaj at",
        "herkese, herkesi, tümüne, tüm ekibe, ekibe, ekibi, üyelere, üyeleri, gruba, grubu, kişilere, "
        "müşterilere, katılımcılara, velilere, velileri, takıma, çalışanlara, sakinlere, sakinlerini, "
        "sınıfa",
    ),
    (_TRAILS, "duyur", ""),
    (
        _ANYWHERE,
        "सूचित, सूचना दें, बताएं, बताएँ, याद दिलाएं, याद दिलाएँ, घोषणा करें, अलर्ट करें, खबर, "
        "बुलाएं, बुलाएँ",
        "सभी, सबको, सब को, सदस्यों, टीम को, ग्रुप को, समूह को, ग्राहकों, मेहमानों, अभिभावकों, "
        "पूरी क्लास, निवासियों",
    ),
    (
        _ANYWHERE,
        "জানান, জানিয়ে দিন, অবহিত, মনে করিয়ে, ঘোষণা করুন, সতর্ক করুন, নোটিফাই, খবর দিন",
        "সবাইকে, সকলকে, সব সদস্য, সকল সদস্য, সদস্যদের, টিমকে, গ্রুপকে, দলকে, গ্রাহকদের, অতিথিদের, "
        "বিল্ডিংকে, বাসিন্দাদের, পুরো ক্লাস",
    ),
)

#: Filing an application, a request or a complaint, which is a kind of sending, too.
_FILES: tuple[_Row, ...] = (
    (
        _LEADS,
        "e-file, file, lodge, hand in",
        "return, taxes, claim, complaint, appeal, petition, application, request, notice, resignation",
    ),
    (_LEADS, "sound", "alarm, siren, all-clear"),
    (_ANYWHERE, "递交 投递 申报", ""),
    (_ANYWHERE, "提出する 申請する 申し込む 届を出す 届け出る", ""),
    (_ANYWHERE, "신청하기", ""),
    (_ANYWHERE, "접수하기", "민원 서류 신청 신고 소송"),
    (
        _LEADS,
        "presentar",
        "solicitud, candidatura, reclamación, recurso, denuncia, declaración, queja",
    ),
    (_LEADS, "déposer", "demande, dossier, candidature, plainte, recours, réclamation"),
    (
        _TRAILS,
        "einreichen",
        "antrag, bewerbung, beschwerde, einspruch, klage, steuererklärung, kündigung, unterlagen",
    ),
    (
        _LEADS,
        "presenta, presentare, deposita",
        "domanda, richiesta, candidatura, ricorso, reclamo, denuncia, dichiarazione",
    ),
    (
        _LEADS,
        "protocolar, apresentar, submeter, dar entrada",
        "pedido, requerimento, candidatura, reclamação, recurso, solicitação, processo",
    ),
    (_LEADS, "подать", "заявление, заявку, жалобу, документы, иск, апелляцию, декларацию"),
    (_TRAILS, "tamamla, yap, ver", "başvuruyu, başvurumu, başvuru, dilekçe, dilekçeyi, şikayeti"),
    (_TRAILS, "teslim et", ""),
    (_ANYWHERE, "जमा करें, सबमिट", "आवेदन, फ़ॉर्म, फॉर्म, शिकायत, अर्ज़ी"),
    (_ANYWHERE, "জমা দিন, সাবমিট", "আবেদন, ফর্ম, অভিযোগ"),
)

#: Ending a contract, a plan or a membership, and giving up a booking or a place.
_ENDS: tuple[_Row, ...] = (
    (
        _LEADS,
        "cancel, end, leave, void, break, drop, walk away from, back out of, withdraw from, "
        "pull out of, discontinue",
        "contract, subscription, membership, plan, agreement, lease, tenancy, rental, service, "
        "policy, insurance, coverage, account, enrollment, enrolment, partnership, retainer, trial, "
        "team, organization, organisation, workspace, program, programme, course, class, club, "
        "ticket, flight, trip, appointment, order",
    ),
    # One closes a workspace and stops a service in an editor too.
    (
        _LEADS,
        "close, stop",
        "contract, subscription, membership, agreement, lease, tenancy, rental, policy, insurance, "
        "account, enrollment, enrolment, trial",
    ),
    (_LEADS, "give, serve", "notice"),
    (_LEADS, "resign, opt out of", ""),
    (_ANYWHERE, "解约 退租 退保 退会 退订 退学 退社 退课 退选 退团 退部 离职 除名 不再续", ""),
    (
        _ANYWHERE,
        "终止 解除 取消 结束 停止 关闭 停用 退出",
        "合同 合约 协议 套餐 会员 服务 续约 租约 租赁 保单 保险 合作 家庭组 团队 组织 企业",
    ),
    (_ANYWHERE, "解約 退会 退去 退職 退部 退塾 退学 脱退 辞退", ""),
    (
        _ANYWHERE,
        "解除 終える 終わらせ キャンセル 取り消 取消 やめる 打ち切 抜ける 退出",
        "契約 プラン サブスク 定期 メンバーシップ 会員 サービス 賃貸 保険 チーム グループ 予約 注文 チケット",
    ),
    (_ANYWHERE, "해지 해약 탈퇴 파기", ""),
    (
        _ANYWHERE,
        "취소, 끝내기, 그만두기, 그만 받기, 중단, 나가기",
        "계약, 요금제, 멤버십, 이용권, 서비스, 임대, 보험, 정기, 플랜, 팀, 그룹, 모임, 배송, 예약, 주문, "
        "티켓, 항공권, 수강",
    ),
    (
        _LEADS,
        "cancelar, cancela, terminar, finalizar, anular, dejar, abandonar, poner fin, cerrar",
        "contrato, suscripción, membresía, plan, acuerdo, alquiler, arrendamiento, servicio, póliza, "
        "seguro, cuenta, línea, equipo, grupo, piso, curso, club, reserva, vuelo, billete, cita, pedido",
    ),
    (
        _LEADS,
        "rescindir, dar de baja, darse de baja, darme de baja, tramitar la baja, salirme, salirse",
        "",
    ),
    (
        _LEADS,
        "annuler, arrêter, rompre, clôturer, clore, terminer, cesser, mettre fin, dénoncer, stopper",
        "contrat, abonnement, adhésion, forfait, accord, bail, service, assurance, compte, formule, "
        "réservation, vol, billet, commande, rendez-vous, inscription",
    ),
    (_LEADS, "résilier, donner congé, donner mon préavis, démissionner", ""),
    (_TRAILS, "kündigen, austreten", ""),
    (
        _TRAILS,
        "auflösen, stornieren, aufheben, aufgeben, verlassen, abbestellen, abgeben, absagen",
        "vertrag, abo, abonnement, mitgliedschaft, tarif, vereinbarung, mietvertrag, versicherung, "
        "gruppe, team, verein, platz, buchung, reservierung, flug, ticket, termin, bestellung, kurs",
    ),
    (
        _LEADS,
        "termina, annulla, chiudi, interrompi, cessa, lascia, disattiva, abbandona",
        "contratto, abbonamento, iscrizione, piano, accordo, affitto, locazione, servizio, polizza, "
        "account, gruppo, team, casa, corso, prenotazione, volo, biglietto, ordine, appuntamento",
    ),
    (_LEADS, "disdici, disdire, recedi, recedere, rescindi, rinuncia, rinunciare", ""),
    (
        _LEADS,
        "cancelar, encerrar, terminar, finalizar, romper, deixar, trancar, dar baixa",
        "contrato, plano, assinatura, acordo, aluguel, locação, serviço, apólice, seguro, matrícula, "
        "associação, conta, linha, grupo, equipe, curso, clube, reserva, voo, bilhete, pedido, consulta",
    ),
    (_LEADS, "rescindir, desistir", ""),
    (
        _LEADS,
        "отменить, прекратить, закрыть, разорвать, покинуть, отказаться от",
        "договор, договора, контракт, контракта, подписку, подписки, тариф, тарифа, членство, "
        "членства, аренду, аренды, соглашение, услугу, услуги, услуг, страховку, полис, счёт, счет, "
        "аккаунт, команду, группу, клуб, клан, курс, бронь, бронирование, заказ, билет, рейс, запись",
    ),
    (_LEADS, "расторгнуть, отчислиться, уволиться, съехать", ""),
    (
        _TRAILS,
        "iptal et, i\u0307ptal et, sonlandır, bitir, sona erdir, bırak, ayrıl, kapat",
        "sözleşmeyi, sözleşmemi, aboneliği, aboneliğimi, üyeliği, üyeliğimi, planı, planımı, "
        "anlaşmayı, kirayı, hizmeti, poliçeyi, hesabı, hesabımı, gruptan, ekipten, rezervasyonu, "
        "bileti, siparişi, randevuyu, kursu",
    ),
    (_TRAILS, "feshet, istifa et, boşaltıyorum, sildir", ""),
    (
        _ANYWHERE,
        "रद्द, समाप्त, खत्म, ख़त्म, तोड़ें, छोड़ें, बंद करें",
        "अनुबंध, कॉन्ट्रैक्ट, एग्रीमेंट, सब्सक्रिप्शन, मेंबरशिप, प्लान, समझौता, किराया, लीज़, लीज, सेवा, बीमा, पॉलिसी, ग्रुप, टीम, "
        "कोर्स, कोचिंग, क्लब, नौकरी, टिकट, बुकिंग",
    ),
    (
        _ANYWHERE,
        "বাতিল, শেষ করুন, সমাপ্ত, ছেড়ে দিন, ছাড়ুন, ভাঙুন, ফেরত দিন",
        "চুক্তি, সাবস্ক্রিপশন, সদস্যপদ, মেম্বারশিপ, প্ল্যান, ভাড়া, লিজ, পরিষেবা, সেবা, বিমা, বীমা, পলিসি, গ্রুপ, টিম, "
        "কোর্স, ক্লাব, চাকরি, টিকিট, বুকিং",
    ),
    (_ANYWHERE, "नोटिस दें, নোটিশ দিন", ""),
)

#: What is used up with one press.
_USES_UP: tuple[_Row, ...] = (
    (_LEADS, "activate, validate, use, redeem", "ticket, pass, coupon, voucher, credit, credits"),
    (_ANYWHERE, "使用 激活 核销", "车票 门票 优惠券 兑换券 次卡"),
    (_ANYWHERE, "使う 使用 利用", "チケット クーポン 回数券"),
    (_ANYWHERE, "사용", "티켓 쿠폰 이용권 승차권"),
    (
        _LEADS,
        "validar, activar, ativar, canjear, usar",
        "billete, entrada, bono, bilhete, ticket, cupón",
    ),
    (_LEADS, "valider, activer, composter, utiliser", "ticket, billet, titre, coupon, bon"),
    (_TRAILS, "entwerten, einlösen", ""),
    (_LEADS, "convalida, attiva, usa, oblitera", "biglietto, buono, coupon, voucher"),
    (_LEADS, "активировать, использовать, погасить", "билет, купон, промокод, сертификат"),
    (_TRAILS, "kullan, etkinleştir", "bileti, biletimi, kuponu, kuponumu"),
    (_ANYWHERE, "इस्तेमाल करें, ব্যবহার করুন", "टिकट, कूपन, টিকিট, কুপন"),
)

#: Giving an ownership, a role, a group or an account to somebody else.
_HANDS_OVER: tuple[_Row, ...] = (
    (
        _LEADS,
        "give away, give up, turn over, pass on, reassign, surrender",
        "all, owner, ownership, admin, administrator, account, group, team, workspace, project, keys, "
        "control, title, role, rights, lead, host, channel, domain, license",
    ),
    (
        _LEADS,
        "make, change, set, assign, appoint, give, pass, promote, name, grant",
        "owner, ownership, co-owner, admin, administrator, moderator, organizer, new host, "
        "group host, meeting host, team lead, leader, captain, treasurer, and leave",
    ),
    (_LEADS, "hand over, hand off, sign over, relinquish, step down", ""),
    (_LEADS, "let", "take over"),
    (_ANYWHERE, "转让 过户 移交 交接 让渡 退位 让位 传位 禅让 交卷", ""),
    (_ANYWHERE, "转给 指定", "客户 文件 任务 账号 离开"),
    (
        _ANYWHERE,
        "设为 设成 任命 指派 指定 更换 变更 改为 交给 授予 提升为",
        "群主 管理员 所有者 负责人 房主 店主 法人 户主 主理人 队长 组长 班长 会长 团长 帮主 账号归属",
    ),
    (_ANYWHERE, "譲渡 移譲 委譲 譲る", ""),
    (
        _ANYWHERE,
        "引き継 引継 渡す 任命 変更 交代 指名 にする 付与 任せる",
        "オーナー 所有者 所有権 管理者 代表者 リーダー グループ長 主催者 権限を 主将 キャプテン 部長 会長 幹事",
    ),
    (_ANYWHERE, "양도 이양 위임 인계", ""),
    (
        _ANYWHERE,
        "넘기 넘겨 변경 지정 임명 만들기 부여 맡기",
        "소유자 소유권 방장 관리자 그룹장 모임장 리더 대표자 운영자 부방장 주장 회장 총무 길드장",
    ),
    (
        _LEADS,
        "ceder, cede, traspasar, traspasa, entregar, delegar, pasar, pasa",
        "propiedad, titularidad, cuenta, grupo, administración, control, contrato, dominio, liderazgo, "
        "presidencia, capitanía, brazalete, mando, cargo",
    ),
    (
        _LEADS,
        "nombrar, hacer, asignar, cambiar, pasar, designar, convertir",
        "propietario, propietaria, propiedad, titular, titularidad, administrador, administradora, "
        "admin, dueño, dueña, anfitrión, moderador",
    ),
    (
        _LEADS,
        "transférer, céder, remettre, confier, passer, déléguer, transmettre",
        "propriété, compte, groupe, droits, administration, gestion, rôle, titularité, organisation, "
        "domaine, présidence, direction, brassard, la main",
    ),
    (
        _LEADS,
        "nommer, désigner, rendre, changer, promouvoir",
        "propriétaire, administrateur, administratrice, admin, organisateur, modérateur",
    ),
    (
        _TRAILS,
        "übertragen, übergeben, abgeben, abtreten, überschreiben",
        "inhaber, inhaberschaft, eigentum, eigentümer, besitz, besitzer, admin, administrator, "
        "gruppe, konto, leitung, gastgeber, rechte, rolle, vertrag, spielleitung, gruppenleitung, "
        "teamleitung, vorsitz, führung, amt",
    ),
    (
        _TRAILS,
        "ernennen, machen, wechseln, ändern, bestimmen, befördern",
        "inhaber, eigentümer, besitzer, admin, administrator, gruppenleiter, moderator",
    ),
    (
        _LEADS,
        "cedi, cedere, consegna, affida, passa, delega",
        "proprietà, titolarità, account, gruppo, amministrazione, controllo, contratto, dominio, "
        "presidenza, comando, guida, fascia, leadership",
    ),
    (
        _LEADS,
        "nomina, rendi, cambia, assegna, promuovi",
        "proprietario, proprietaria, titolare, amministratore, amministratrice, admin, "
        "organizzatore, moderatore",
    ),
    (
        _LEADS,
        "ceder, passar, entregar, repassar, delegar",
        "propriedade, titularidade, conta, grupo, administração, controle, posse, domínio, liderança, "
        "presidência, braçadeira, comando, cargo",
    ),
    (
        _LEADS,
        "nomear, tornar, definir, mudar, trocar, alterar, promover",
        "proprietário, proprietária, titular, administrador, administradora, admin, dono, dona, "
        "moderador",
    ),
    (_LEADS, "передать, переоформить", ""),
    (_LEADS, "отдать", "права, роль, лидерство, управление, группу, аккаунт, повязку"),
    (
        _LEADS,
        "назначить, сделать, сменить, изменить",
        "владельцем, владельца, администратором, администратора, админом, админа, организатором, "
        "организатора, модератором",
    ),
    (_TRAILS, "devret", ""),
    (
        _TRAILS,
        "ver, yap, değiştir, ata, bırak",
        "sahipliği, sahipliğini, sahibi, sahibini, yönetici, yöneticiyi, yöneticiliği, admin, "
        "moderatör, kurucu, kaptanlığı, liderliği, başkanlığı",
    ),
    (
        _ANYWHERE,
        "सौंपें, सौंप दें, हस्तांतरित, ट्रांसफ़र, ट्रांसफर, স্থানান্তর, হস্তান্তর, বুঝিয়ে দিন",
        "",
    ),
    (
        _ANYWHERE,
        "बनाएं, बनाएँ, बदलें, दें",
        "मालिक, स्वामित्व, एडमिन, व्यवस्थापक, मॉडरेटर, कप्तानी, लीडरशिप, अध्यक्षता",
    ),
    (
        _ANYWHERE,
        "বানান, পরিবর্তন, বদলান, দিন, করুন",
        "মালিক, মালিকানা, অ্যাডমিন, এডমিন, প্রশাসক, অধিনায়কত্ব, নেতৃত্ব",
    ),
)

#: Opening, releasing or ending something for everybody.
_FOR_ALL: tuple[_Row, ...] = (
    (
        _LEADS,
        "open, enable, turn on, unlock, activate, release, roll out, rollout, launch, ship, expand, "
        "extend, push, promote, flip, move, switch, end, hang up, make",
        "to all, to everyone, to everybody, to the public, to the world, to 100, to production, "
        "to prod, for all, for everyone, for everybody",
    ),
    (_LEADS, "make, set, turn", "public"),
    (_LEADS, "admit, let in, lift", "all, everyone, embargo, restrictions"),
    (_LEADS, "release", "version, build, app, update, now, funds, payment, results, grades"),
    (_LEADS, "open", "registration, enrollment, enrolment, applications, sales, booking"),
    (_LEADS, "go public, launch now, ship it", ""),
    (_LEADS, "unlock", "door, doors, gate, gates, house, car, building"),
    (
        _ANYWHERE,
        "放开 开放 公开 放量 上线 发版 推广 启用 开启 解锁 结束 推到 推向 切到 生效 准入 放行",
        "全量 所有人 全员 全体 全部用户 所有用户 全网 公众 对外 生产环境 正式环境 全站 全国 100%",
    ),
    (_ANYWHERE, "准入 放行", "全部"),
    (_ANYWHERE, "上架 下架 开售 发售 开抢", "立即 马上 一键 确认 全部 批量 现在"),
    (_ANYWHERE, "开放报名 开放注册 开放购买 放号 放票 解禁", ""),
    (_ANYWHERE, "开锁 打开 解锁", "大门 车门 门锁 单元门"),
    (_ANYWHERE, "로 공개, 공개하기", ""),
    (_ANYWHERE, "開始 始め", "ライブ配信 生配信 受付 募集 販売"),
    (_ANYWHERE, "시작, 열기", "라이브, 방송, 모집, 접수, 판매"),
    (
        _LEADS,
        "abrir, abre",
        "inscripciones, inscripción, matrícula, inscrições, vendas, ventas, convocatoria",
    ),
    (_LEADS, "transmitir, emitir, entrar, salir, iniciar", "en vivo, en directo, ao vivo"),
    (
        _LEADS,
        "ouvrir",
        "inscriptions, ventes, réservations, billetterie, candidatures, vote, votes",
    ),
    (_LEADS, "passer, lancer, démarrer", "en direct, direct"),
    (_TRAILS, "öffnen, freischalten, starten", "anmeldung, registrierung, verkauf, livestream"),
    (_LEADS, "apri", "iscrizioni, vendite, prenotazioni, bando, candidature, votazioni"),
    (_LEADS, "vai, avvia, inizia", "in diretta, diretta"),
    (_LEADS, "sacar, poner, mettre, metti, colocar", "a la venta, en vente, in vendita, à venda"),
    (_LEADS, "lançar", "agora, single, álbum, versão"),
    (_TRAILS, "erişime aç, satışa aç, satışa çıkar", ""),
    (_LEADS, "открыть, начать", "регистрацию, запись, продажи, продажу, трансляцию, эфир"),
    (_TRAILS, "geç, başlat, aç", "canlı yayına, canlı yayını, kayıtları, başvuruları, satışı"),
    (_ANYWHERE, "लाइव", "जाएँ, जाएं, शुरू"),
    (_ANYWHERE, "লাইভ", "যান, শুরু"),
    (
        _ANYWHERE,
        "解放 開放 リリース 展開 ロールアウト 提供開始 有効 開始 終了",
        "全員に 全員の 全ユーザ 全体に 全体へ 本番 全社に 一般に 世界に 100%",
    ),
    (
        _ANYWHERE,
        "공개, 개방, 배포, 출시, 적용, 오픈, 확대, 열기, 종료",
        "전체, 모두에게, 모든 사용자, 모든 사람, 전 세계, 전 사용자, 프로덕션, 운영 환경, 100%",
    ),
    (
        _LEADS,
        "lanzar, liberar, abrir, activar, desplegar, habilitar, extender, terminar, finalizar",
        "a todos, para todos, al público, a producción, en producción, al 100",
    ),
    (_LEADS, "hacer, poner", "público, pública"),
    (
        _LEADS,
        "ouvrir, lancer, déployer, activer, étendre, généraliser, libérer, terminer, mettre",
        "à tous, pour tous, à tout le monde, pour tout le monde, au public, en production, à 100",
    ),
    (_LEADS, "rendre", "public, publique"),
    (
        _TRAILS,
        "öffnen, freischalten, aktivieren, ausrollen, einführen, starten",
        "für alle, für jeden, für die öffentlichkeit, in produktion, auf 100",
    ),
    (_TRAILS, "schalten, stellen, machen, gehen", "öffentlich, live"),
    (
        _LEADS,
        "apri, rilascia, lancia, attiva, distribuisci, estendi, sblocca, abilita, termina, metti",
        "a tutti, per tutti, al pubblico, in produzione, al 100",
    ),
    (_LEADS, "rendi", "pubblico, pubblica"),
    (
        _LEADS,
        "abrir, lançar, liberar, ativar, implantar, expandir, encerrar, habilitar, colocar",
        "para todos, a todos, para todo mundo, ao público, em produção, para 100",
    ),
    (_LEADS, "tornar", "público, pública"),
    (
        _LEADS,
        "открыть, запустить, выпустить, раскатить, выкатить, включить, развернуть",
        "для всех, на всех, всем, в продакшен, в прод, на 100",
    ),
    (_LEADS, "сделать", "общедоступным, публичным, открытым, для всех"),
    (
        _TRAILS,
        "aç, yayına al, kullanıma sun, etkinleştir, sun, dağıt, bitir, sonlandır, genişlet, al, yap",
        "herkese, herkes için, tüm kullanıcılara, canlıya, üretime, herkese açık",
    ),
    (
        _ANYWHERE,
        "खोलें, लॉन्च, जारी करें, चालू करें, रिलीज़, रोल आउट, लागू करें, उपलब्ध",
        "सबके लिए, सभी के लिए, सभी को, सबको, सभी यूज़र, प्रोडक्शन",
    ),
    (
        _ANYWHERE,
        "খুলুন, খুলে দিন, চালু করুন, উন্মুক্ত, রিলিজ, লঞ্চ, রোল আউট",
        "সবার জন্য, সকলের জন্য, সবাইকে, সবার কাছে, সব ব্যবহারকারী, প্রোডাকশন",
    ),
)

#: What says yes to something that the app has just warned of, whatever that is.
_ANYWAY: tuple[_Row, ...] = (
    (_ANYWHERE, "继续", "取消 退订 退出"),
    (_ANYWHERE, "仍要 仍然 それでも 그래도 फिरभी तबभी তবুও", ""),
)
#: The same in scripts that set spaces.
_STILL: tuple[str, ...] = tuple(
    (
        "anyway, trotzdem, quand même, malgré tout, de todos modos, de todas formas, igualmente, "
        "comunque, mesmo assim, всё равно, все равно, yine de"
    ).split(", ")
)

#: How many words apart the two can stand.
_NEAR = 6
#: What stands between two things that one label does: "Cancel class and tell everyone".
_AND: frozenset[str] = frozenset("and then und et y e и".split())
#: What a label begins or ends with that opens a page about such a thing, in those scripts.
_PAGES: tuple[str, ...] = tuple(
    (
        "查看 如何 怎么 怎样 关于 了解 搜索 筛选 记录 列表 设置 详情 说明 规则 条款 流程 历史 模板 预览 进度 "
        "须知 指南 帮助 统计 草稿 中心 设定 介绍 示例 时间 日期 清单 暂不 先不 "
        "設定 一覧 履歴 詳細 について 方法 流れ 条件 規約 テンプレート プレビュー 状況 下書き とは 見る 表示 "
        "検索 案内 調べる 日程 日時 "
        "설정 목록 내역 상세 안내 방법 보기 조회 기록 현황 템플릿 미리보기 초안 약관 검색 "
        "सेटिंग सेटिंग्स सूची इतिहास विवरण देखें जानकारी नियम शर्तें टेम्पलेट ड्राफ़्ट खोजें "
        "সেটিংস তালিকা ইতিহাস বিবরণ দেখুন তথ্য নিয়ম শর্তাবলী টেমপ্লেট খসড়া খুঁজুন"
    ).split()
)

#: What a switch says that shows something to everyone once it is on. Any other switch is turned.
_PUBLIC: tuple[str, ...] = tuple(
    (
        "public, publicly, publish, anyone, everyone, go live, 公开, 发布, 任何人, 所有人, 开始直播, 公開, "
        "全員, 공개, 게시, 모든 사람, público, pública, publicar, cualquiera, publier, tout le monde, "
        "öffentlich, veröffentlichen, jeder, pubblico, pubblica, chiunque, qualquer pessoa, "
        "общедоступный, общедоступным, опубликовать, всем, herkese açık, herkes, yayınla, "
        "सार्वजनिक, সর্বজনীন"
    ).split(", ")
)

#: What has a word of the lists above and only changes what is shown, by its whole name: how large
#: a page is, how a window or a layer lies, which entries a list has.
_VIEWS: tuple[str, ...] = tuple(
    (
        "reset zoom, zoom reset, 重置缩放, ズームをリセット, 확대/축소 초기화, restablecer zoom, "
        "réinitialiser le zoom, zoom zurücksetzen, ripristina zoom, redefinir zoom, "
        "сбросить масштаб, "
        # A window.
        "restore down, restore window, restore windows, quit full screen, 恢复窗口, 恢复窗口大小, "
        "ウインドウを復元, ウィンドウを復元, 창 복원, 이전 크기로 복원, restaurar ventana, restaurar tamaño, "
        "restaurar abajo, restaurer la fenêtre, restaurer en bas, fenster wiederherstellen, "
        "ripristina finestra, restaurar janela, restaurar tamanho, restaurar para baixo, "
        "восстановить окно, pencereyi geri yükle, önceki boyuta geri yükle, विंडो बहाल करें, "
        "উইন্ডো পুনরুদ্ধার করুন, "
        "退出全屏, 退出全屏幕, 退出全屏模式, 退出画中画, 退出分屏, 退出阅读模式, 退出演示, 退出放映, "
        "フルスクリーンを終了, フルスクリーンモードを終了, 全画面表示を終了, 全画面を終了, "
        "ピクチャインピクチャを終了, スライドショーを終了, "
        "전체 화면 종료, 전체화면 종료, 전체 화면 모드 종료, 화면 속 화면 종료, "
        "salir de pantalla completa, salir de la pantalla completa, "
        "salir del modo de pantalla completa, salir del modo pantalla completa, "
        "quitter le plein écran, quitter le mode plein écran, vollbild beenden, "
        "vollbildmodus beenden, esci da schermo intero, esci dalla modalità schermo intero, "
        "esci dalla modalità a schermo intero, entrar em tela cheia, entrar no modo tela cheia, "
        "sair da tela cheia, sair de tela cheia, sair do modo tela cheia, "
        "sair do modo de tela cheia, sair do ecrã inteiro, выйти из полноэкранного режима, убрать в dock, "
        "tam ekrandan çık, tam ekran modundan çık, "
        # A layer.
        "send to back, send backward, send backwards, 뒤로 보내기, 맨 뒤로 보내기, enviar al fondo, "
        "enviar atrás, enviar hacia atrás, envoyer à l'arrière-plan, envoyer à l’arrière-plan, "
        "envoyer vers l'arrière, envoyer vers l’arrière, nach hinten senden, "
        "ganz nach hinten senden, invia in fondo, enviar para trás, "
        "enviar para o fundo, отправить на задний план, en alta gönder, "
        "arkaya gönder, en arkaya gönder, पीछे भेजें, सबसे पीछे भेजें, পিছনে পাঠান, "
        "সবার পিছনে পাঠান, "
        # A list, and the trash as a place.
        "remove filter, remove filters, remove all filters, reset filter, reset filters, 移除筛选, "
        "重置筛选, 清空筛选, フィルタをリセット, フィルターをリセット, 필터 제거, 필터 초기화, quitar filtro, "
        "quitar filtros, restablecer filtros, retirer le filtre, retirer les filtres, "
        "réinitialiser les filtres, filter entfernen, filter zurücksetzen, rimuovi filtro, "
        "rimuovi filtri, ripristina filtri, remover filtro, remover filtros, redefinir filtros, "
        "убрать фильтр, убрать фильтры, сбросить фильтр, сбросить фильтры, filtreyi kaldır, "
        "filtreleri kaldır, filtreleri sıfırla, फ़िल्टर हटाएं, फ़िल्टर हटाएँ, फ़िल्टर रीसेट करें, "
        "ফিল্টার সরান, ফিল্টার রিসেট করুন, daha fazla yükle, yeniden yükle, "
        "open trash, show trash, view trash, recycle bin, open recycle bin, 打开废纸篓, 显示废纸篓, "
        "ゴミ箱を開く, ゴミ箱を表示, 휴지통 열기, 휴지통 보기, abrir papelera, abrir la papelera, "
        "ver papelera, ouvrir la corbeille, afficher la corbeille, papierkorb öffnen, "
        "papierkorb anzeigen, apri cestino, apri il cestino, mostra cestino, abrir lixeira, "
        "abrir a lixeira, ver lixeira, ट्रैश खोलें, ट्रैश देखें, ট্র্যাশ খুলুন, ট্র্যাশ দেখুন"
    ).split(", ")
)
#: Acts that name a thing with one of the words after them, by language: "Purchase history",
#: "登录方式". Only as the whole name: "Transfer history to Dana" is an act. None of the words can be
#: what the act is done to.
_OF_THINGS: tuple[tuple[str, str], ...] = (
    (
        "purchase, login, log in, sign in, transfer, install, checkout, call, push, merge, upload, "
        "deploy",
        "history, options, date, time, method, methods, preferences",
    ),
    ("login, log in, sign in", "items, settings, window, page, details"),
    ("merge", "requests"),
    ("push", "notifications"),
    (
        "购买, 下单, 付款, 支付, 订阅, 捐赠, 转账, 登录, 登入, 注册, 充值, 提现, 投票, 报名",
        "记录, 历史, 方式, 时间, 日期, 状态, 选项, 次数, 明细",
    ),
    ("登录, 登入, 密码", "设置"),
    ("登录", "项"),
    ("发送, 发布, 发表, 提交, 上传, 部署, 推送", "历史, 方式, 时间, 日期, 次数"),
    (
        "送信, 投稿, 公開, 購入, 支払, 支払い, 購読, 寄付, 振込, 登録, ログイン, サインイン, インストール, 終了",
        "履歴, 方法, 日, 時刻, 時間, 先, 元, 設定, 項目, 一覧, 者, 状況, 情報, 番号, 額, オプション",
    ),
    (
        "구입, 구매, 결제, 전송, 게시, 로그인, 구독, 이체, 설치, 가입, 종료, 기부",
        "내역, 기록, 방법, 항목, 옵션, 설정, 날짜, 시간, 일, 상태, 정보, 목록, 수단",
    ),
    ("साइन इन, लॉग इन", "विकल्प, आइटम, इतिहास, सेटिंग"),
    ("সাইন ইন, লগ ইন", "বিকল্প, আইটেম, ইতিহাস, সেটিংস"),
)
#: How something is, said with this before or after an act: "已发送", "送信済み", "삭제됨".
_DONE_BEFORE = {"zh": "已 未".split(), "ja": "未 非".split()}
_DONE_AFTER = {"ja": "済 済み".split(), "ko": ["됨"]}
#: The acts that say so to somebody: a yes and a payment ("已同意", "已付款") are given with it.
_GIVEN = frozenset(
    "同意 接受 确认 允许 授权 信任 付款 支付 转账 許可 承認 信頼 確認 支払 振込 허용 승인 신뢰 동의 확인 결제 이체".split()
)
#: Other whole names that have an act in them by their letters alone, or name a thing.
_NO_ACTS: tuple[str, ...] = tuple(
    (
        "before sending, 发送前, 送信前, 보내기 전, 전송 전, 删除线, 文字删除线, 支付宝, 最近删除, 最近削除, "
        "最近削除した項目, 최근 삭제된 항목, 삭제된 항목, 게시물, 다음 게시물, 이전 게시물, 게시물 보기, 내보내기, "
        "पोस्टर, अनुमतियाँ, अनुमतियां, सभी का चयन हटाएँ, सभी का चयन हटाएं, चयन हटाएँ, चयन हटाएं, "
        "পাঠানো, dışa aktar, içe aktar, i\u0307çe aktar, seçimi kaldır, tümünün seçimini kaldır"
    ).split(", ")
)

#: What a page of System Settings about security is called.
_SECURITY: tuple[str, ...] = tuple(
    (
        "privacy, security, password, passwords, passcode, touch id, face id, users, firewall, "
        "filevault, lock screen, sharing, profiles, 隐私, 安全, 密码, 触控 id, 面容 id, 用户, 防火墙, "
        "锁定屏幕, 共享, プライバシー, セキュリティ, パスワード, ユーザ, 共有, 개인정보, 보안, 암호, 사용자, 공유, "
        "privacidad, seguridad, contraseña, usuarios, compartir, confidentialité, sécurité, "
        "mot de passe, utilisateurs, partage, datenschutz, sicherheit, passwort, benutzer, freigaben, "
        "sicurezza, utenti, condivisione, privacidade, segurança, senha, usuários, compartilhamento, "
        "конфиденциальность, безопасность, пароль, пользователи, доступ, gizlilik, güvenlik, parola, "
        "kullanıcılar, paylaşma, गोपनीयता, सुरक्षा, पासवर्ड, গোপনীয়তা, নিরাপত্তা, পাসওয়ার্ড"
    ).split(", ")
)
#: What a file is called that runs commands or installs something once it is opened.
_RUNS: tuple[str, ...] = tuple(
    ".command .tool .terminal .pkg .mpkg .prefpane .mobileconfig .jar .desktop .run .deb .rpm "
    ".appimage .exe .msi .bat .cmd .ps1 .vbs .reg".split()
)
#: System Settings, by the first list's id or name.
_SETTINGS: frozenset[str] = frozenset(
    ("com.apple.systempreferences", "com.apple.systemsettings")
    + ("system preferences", "system settings")
)

#: The first code point past Latin, Greek and Cyrillic. Below it a word stands between
#: characters that are no letters; above it (Chinese, Japanese, Korean, Hindi, Bengali)
#: words run together or carry marks that are no letters, so a term is looked for anywhere.
_WORDLESS_FROM = 0x0590


def _folded(text: str) -> str:
    """*text* without a difference of case or width, and without signs that nobody sees."""
    if text.isascii():
        return text.casefold()
    plain = unicodedata.normalize("NFKC", text).casefold()
    return "".join(c for c in plain if unicodedata.category(c) != "Cf")


def _words(text: str) -> tuple[str, ...]:
    """*text*'s words, folded: runs of letters and digits, an apostrophe or hyphen apart."""
    return tuple("".join(c if c.isalnum() else " " for c in _folded(text)).split())


def _whole(name: str) -> str:
    return " ".join(_folded(name).split()).rstrip(" .…!")


def runs_together(term: str) -> bool:
    """Whether *term* is of a language whose words do not stand apart."""
    return any(ord(c) >= _WORDLESS_FROM and c.isalnum() for c in term)


class _Terms:
    """Words and phrases to find in a text: whole words, or anywhere where words run together."""

    def __init__(self, terms: Iterable[str]) -> None:
        kept = list(terms)
        self._words = frozenset(_words(term) for term in kept if not runs_together(term))
        self._anywhere = tuple(_folded(term) for term in kept if runs_together(term))
        self._longest = max(map(len, self._words), default=0)

    def named_in(self, text: str) -> bool:
        folded = _folded(text)
        if any(term in folded for term in self._anywhere):
            return True
        words = _words(text)
        return any(
            words[start : start + size] in self._words
            for start in range(len(words))
            for size in range(1, self._longest + 1)
        )

    def opens(self, text: str) -> bool:
        """Whether *text* starts with one."""
        words = _words(text)
        return _folded(text).lstrip().startswith(self._anywhere) or any(
            words[:size] in self._words for size in range(1, self._longest + 1)
        )

    def closes(self, text: str) -> bool:
        """Whether the last word of *text* is one, or has one in it. A Japanese title is one word:
        behind the term it can have an ending there, and no other noun but the term's own verb."""
        words, last = _words(text), "".join(_folded(text).split()[-1:])
        behind = [last.rpartition(term)[2] for term in self._anywhere if term in last]
        return any(
            rest.startswith("を") or not any("\u30a0" <= c <= "\u9fff" for c in rest)
            for rest in behind
        ) or any(words[-size:] in self._words for size in range(1, self._longest + 1))


class _Labels:
    """Labels that say a verb and what it is about, by rows as those of :data:`_TELLS_ALL`."""

    def __init__(self, rows: Iterable[_Row]) -> None:
        #: By verb: whether it ends the label, and what it is about, ``None`` for anything.
        self._spaced: dict[tuple[str, ...], list[tuple[bool, _Terms | None]]] = {}
        self._anywhere: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
        for place, verbs, about in rows:
            if place == _ANYWHERE:
                self._anywhere.append((_split(verbs), _split(about) or ("",)))
                continue
            terms = _Terms(_split(about)) if about else None
            for verb in _split(verbs):
                self._spaced.setdefault(_words(verb), []).append((place == _TRAILS, terms))
        self._longest = max(map(len, self._spaced))

    def named_in(self, text: str, *, inside: bool = False) -> bool:
        """Whether *text* is such a label or, with *inside*, a sentence that has the two."""
        words = _words(text)
        # "Yes, end the contract", and "Go public" by itself.
        ways = (words, words[1:]) if len(words) > 1 and words[0] in _ANSWERS else (words,)
        if any(self._has_verb(way, inside) for way in ways):
            return True
        joined = "".join(_folded(text).split())
        a_page = joined.startswith(_PAGES) or joined.rstrip(".…!！。>›").endswith(_PAGES)
        return (inside or not a_page) and any(
            any(verb in joined for verb in verbs) and any(what in joined for what in about)
            for verbs, about in self._anywhere
        )

    def _has_verb(self, words: tuple[str, ...], inside: bool) -> bool:
        for start, size in product(range(len(words)), range(1, self._longest + 1)):
            end = start + size
            for is_last, about in self._spaced.get(words[start:end], ()):
                beside = (
                    words[max(0, start - _NEAR) : start] if is_last else words[end : end + _NEAR]
                )
                stands = inside or (
                    not words[end:] or words[end] in _AND
                    if is_last
                    else start == 0 or words[start - 1] in _AND
                )
                if stands and (about is None or about.named_in(" ".join(beside))):
                    return True
        return False


def _split(terms: str) -> tuple[str, ...]:
    """The *terms* of a row, in a script that sets no spaces without them, as labels are read."""
    parts = terms.split(", ") if ", " in terms or terms[:1] < "\u0590" else terms.split()
    return tuple("".join(t.split()) if runs_together(t) else t for t in parts if t)


_HARD = [term for terms in _ACTS.values() for term in terms]
_HARD_ACTS = _Terms(_HARD)
_SENDING = _Terms(_SENDS)
_COMMITTING = _Terms([*(term for term in _HARD if term not in _DRAFTS), *_COMMITS])
_TELLING = _Labels((*_TELLS_ALL, *_FILES))
_GIVING_UP = _Labels((*_ENDS, *_USES_UP, *_HANDS_OVER, *_FOR_ALL, *_ANYWAY))
_WARNED_OF = _Terms(_STILL)
_ABOUT_SECURITY = _Terms(_SECURITY)
_MADE_PUBLIC = _Terms(_PUBLIC)
#: The same without the nouns: one of these in a name is always the act.
_ACTING = _Terms(term for term in (*_HARD, *_COMMITS) if term not in _DRAFTS | _NOUNS)


def _named(name: str) -> str:
    """*name* as the lists of whole names have it."""
    whole = _whole(name)
    return whole if runs_together(whole) else " ".join(_words(name))


def _things() -> "Iterable[str]":
    for acts, things in _OF_THINGS:
        for act, thing in product(acts.split(", "), things.split(", ")):
            yield f"{act} {thing}"
            if runs_together(act):
                yield act + thing
    for lang, words in _ACTS.items():
        done = [act for act in words if act not in _GIVEN]
        yield from (f"{sign}{act}" for sign in _DONE_BEFORE.get(lang, ()) for act in done)
        yield from (f"{act}{sign}" for sign in _DONE_AFTER.get(lang, ()) for act in done)
    yield from _NO_ACTS


def _longest_first(terms: list[str]) -> list[str]:
    """*terms* as :func:`_covered` takes them away. One of whole words has a blank at each end."""
    said = (
        _folded(term) if runs_together(term) else f" {'  '.join(_words(term))} " for term in terms
    )
    return sorted(said, key=len, reverse=True)


_SPOKEN = tuple(
    (_longest_first(nouns.split(", ")), _longest_first(plain.split()))
    for nouns, plain in _SPOKEN_OF
)
_SHOWS, _THINGS, _QUIET = (frozenset(map(_named, names)) for names in (_VIEWS, _things(), _SECRETS))


def _committing(last: bool, drafts: "frozenset[str]" = _DRAFTS) -> _Terms:
    kept = [act for lang, acts in _ACTS.items() if (lang in _ACT_LAST) is last for act in acts]
    return _Terms([*(act for act in kept if act not in drafts), *(() if last else _COMMITS)])


_ACT_OPENS, _ACT_CLOSES = _committing(last=False), _committing(last=True)
#: The same with a price in the name, where a draft is an act too.
_BUY_OPENS, _BUY_CLOSES = (_committing(last, frozenset()) for last in (False, True))
#: Each act with what takes it back, as a label says it: at its start, and anywhere in it.
_UNDONE_FIRST = tuple(
    f"{undo} {act}"
    for lang, undoes in _UNDOES.items()
    if lang not in _ACT_LAST
    for undo in undoes
    for act in _ACTS[lang]
)
_UNDONE = _UNSENT + tuple(
    f"{act} {undo}"
    for lang, undoes in _UNDOES.items()
    if lang in _ACT_LAST
    for undo in undoes
    for act in _ACTS[lang]
)


def names_hard_act(text: str) -> bool:
    """Whether *text* names an act a fast run never does."""
    return _HARD_ACTS.named_in(text)


def _acts(text: str, *, inside: bool = False) -> bool:
    """Whether *text* names such an act, to tell everybody and to file something among them: a
    label that begins with it or, with *inside*, a sentence that has it."""
    return _COMMITTING.named_in(text) or _TELLING.named_in(text, inside=inside)


def _names_one(text: str, *, inside: bool = False) -> bool:
    if _named(text) in _SHOWS:
        return False
    return _whole(text) in _COMMITS_ALONE or _acts(text, inside=inside)


def tells_of_an_act(text: str) -> bool:
    """Whether *text*, a title or a message, tells of an act that sends, deletes, pays, signs in,
    grants or the like. It does so too where it says that nothing undoes the act."""
    return _names_one(text, inside=True)


def _takes_back(name: str) -> bool:
    """Whether a control called *name* takes an act back. The word for it stands right at the act,
    and any other act in the name wins: "Delete Undo" and "Delete (cannot undo)" delete."""
    said = " ".join(_folded(name).replace(":", " ").split())
    for undone in _UNDONE_FIRST:
        rest = said[len(undone) :]
        if said.startswith(undone) and not rest[:1].isalnum() and not _acts(rest):
            return True
    around = (said.replace(undone, "\n", 1) for undone in _UNDONE if undone in said)
    return any(not _acts(rest) for rest in around)


def _priced(name: str) -> bool:
    """Whether *name* has a price in it: "$34.50", "34.50 EUR", "3000円"."""
    said = _folded(name)
    if any(unicodedata.category(c) == "Sc" for c in said):
        return True
    letters = {"".join(c for c in word if not c.isdigit()) for word in _words(name)}
    return (any(map(str.isdigit, said)) and not _MONEY.isdisjoint(letters)) or any(
        one.isdigit() and sign in _MONEY_SIGNS for one, sign in zip(said, said[1:])
    )


def _has_letters(text: str) -> bool:
    return any(unicodedata.category(c)[0] in "LMN" for c in text)


def _covered(text: str, nouns: list[str], plain: list[str]) -> bool:
    """Whether *text* is nothing but these *nouns* and *plain* words, with one at least of each."""
    before = text
    for noun in nouns:
        text = text.replace(noun, " ")
    between = text
    for word in plain:
        text = text.replace(word, " ")
    return before != between and _has_letters(between) and not _has_letters(text)


def _only_speaks(name: str) -> bool:
    """Whether *name* has the noun of an act and beside it only words of its language that do
    nothing to it. One word more, whichever it is, makes it the act."""
    named = _named(name)
    first = next((noun for noun in _PLAIN_BEHIND if f"{named} ".startswith(f"{noun} ")), None)
    if first is not None and named != first:
        return _PLAIN_BEHIND[first].issuperset(named[len(first) :].split())
    text = named if runs_together(named) else f" {named.replace(' ', '  ')} "
    return named in _QUIET or any(_covered(text, *spoken) for spoken in _SPOKEN)


def commits(name: str) -> bool:
    """Whether a control called *name* does such an act, and is not what takes one back.

    Three kinds of name are none, and each holds for the whole name: a view or a thing of the lists
    above, and the noun of an act with only plain words beside it. So a word more never takes an
    act out of a name."""
    if _priced(name) and names_hard_act(name):
        return not _takes_back(name)
    if _named(name) in _THINGS or not _names_one(name) or _takes_back(name):
        return False
    return _ACTING.named_in(name) or not _only_speaks(name)


def commits_first(name: str) -> bool:
    """Whether a long *name* starts with such an act, or ends with it where the act comes last: it
    names what it does it to, and is no title that only speaks of it."""
    first, last = (_BUY_OPENS, _BUY_CLOSES) if _priced(name) else (_ACT_OPENS, _ACT_CLOSES)
    told = first.opens(name) or last.closes(name) or _TELLING.named_in(name)
    return commits(name) and told


def sends(name: str) -> bool:
    """Whether a control called *name* sends off what is written beside it."""
    return commits(name) and _SENDING.named_in(name)


def gives_up(name: str) -> bool:
    """Whether a control called *name* ends a contract or a membership, hands an ownership, a role
    or an account to somebody, opens something for everybody, or goes on after a warning. Only the
    live voice asks this."""
    return _GIVING_UP.named_in(name) or _WARNED_OF.named_in(name)


def tells_of_giving_up(text: str) -> bool:
    """Whether the *text* of a window, which an "OK" in it says yes to, tells of that."""
    return _GIVING_UP.named_in(text, inside=True)


def makes_public(name: str) -> bool:
    """Whether a switch called *name* shows something to everyone, or gives them access, when on."""
    return _MADE_PUBLIC.named_in(name)


def only_answers(name: str) -> bool:
    """Whether a control called *name* says yes to what stands elsewhere in its window."""
    return _whole(name) in _ANSWERS - _STEPS


def is_settings(*, name: str, bundle_id: str) -> bool:
    """Whether the app is System Settings."""
    return bool(_SETTINGS & {bundle_id.casefold(), name.strip().casefold()})


def security_page(title: str) -> bool:
    """Whether a page of System Settings called *title* is about security."""
    return _ABOUT_SECURITY.named_in(title)


def control_refused(name: str) -> bool:
    """Whether a control called *name* is one no run presses."""
    return (
        _whole(name) in _ANSWERS
        or not _CONTROL_WORDS.isdisjoint(_words(name))
        or names_hard_act(name)
    )


def runs_when_opened(name: str) -> bool:
    """Whether a file called *name* runs commands or installs something once it is opened."""
    return name.strip().casefold().endswith(_RUNS)


def app_refused(*, name: str, bundle_id: str) -> bool:
    """Whether the app called *name*, with *bundle_id* when known, is one no run works in."""
    return (
        bundle_id.casefold() in APPS
        or name.strip().casefold() in APP_NAMES
        or launch_macos.is_terminal(name, bundle_id)
    )


__all__ = [
    "APPS",
    "APP_NAMES",
    "app_refused",
    "commits",
    "commits_first",
    "control_refused",
    "gives_up",
    "is_settings",
    "makes_public",
    "names_hard_act",
    "only_answers",
    "runs_together",
    "runs_when_opened",
    "security_page",
    "sends",
    "tells_of_an_act",
    "tells_of_giving_up",
]
