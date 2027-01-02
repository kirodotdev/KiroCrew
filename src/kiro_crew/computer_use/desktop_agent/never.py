"""What a fast desktop run never does, whatever the decision model answers.

Code decides these, from closed lists, before a request goes out and again before a move
is made:

* **apps** (:func:`app_refused`): the ones that hold settings, passwords, purchases or
  installs, and every terminal a launch refuses (``launch_macos.is_terminal``);
* **a request or a control that names an act that is hard to take back**
  (:func:`names_hard_act`): sending, buying, deleting, signing in or out, granting,
  installing. A request that does goes to the ordinary turn, and a control that does
  stops the run;
* **a control that only answers a question** ("OK", "Continue"), starts a call, a print or the
  like, or commits something by its own name ("Push", :func:`commits`), all in
  :func:`control_refused`: a request may hold those words freely;
* **a window with a password field** is refused by the loop from the window itself
  (``structured.Window.secure``).

A chat on Approve for me leaves less to the person: only a control that commits something
(:func:`commits`), which a draft, a view and a plain step do not (``items.waits_for_a_click``).

The lists are strict on purpose: a word in them that means something harmless costs the
person speed and nothing else. They hold the languages the dashboard speaks. A control
named in another language is still judged by the decision model, which fails closed.
"""

from __future__ import annotations

import unicodedata
from itertools import product, takewhile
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
        "充值, 提现, 打赏, 投票, 报名, 取消预约, 解除绑定, 格式化, 开始直播, 续费, 投递简历, 签署, "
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
    "撤回发送, 取消发送, 撤销发送, 送信を取り消, 送信取消, 보내기 취소, 전송 취소".split(", ")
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

#: What the place is called where deleted things go: by Windows, by macOS and by the dashboard, in
#: the dashboard's languages.
_TRASH: frozenset[str] = frozenset(
    (
        "trash, bin, recycle bin, 废纸篓, 回收站, ゴミ箱, ごみ箱, 휴지통, papelera, papelera de reciclaje, "
        "basurero, corbeille, papierkorb, cestino, lixo, lixeira, reciclagem, корзина, çöp, "
        "çöp kutusu, çöp sepeti, geri dönüşüm kutusu, ट्रैश, रद्दी, रीसायकल बिन, ট্র্যাশ, "
        "রিসাইকেল বিন"
    ).split(", ")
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
        self._longest = max(map(len, self._words))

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


_HARD = [term for terms in _ACTS.values() for term in terms]
_HARD_ACTS = _Terms(_HARD)
_SENDING = _Terms(_SENDS)
_COMMITTING = _Terms([*(term for term in _HARD if term not in _DRAFTS), *_COMMITS])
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
#: Each act by itself, as :func:`_named` has it.
_BY_ITSELF = _COMMITS_ALONE | frozenset(map(_named, (*_HARD, *_COMMITS)))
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


def tells_of_an_act(text: str) -> bool:
    """Whether *text*, a title or a message, tells of an act that sends, deletes, pays, signs in,
    grants or the like. It does so too where it says that nothing undoes the act."""
    if _named(text) in _SHOWS:
        return False
    return _whole(text) in _COMMITS_ALONE or _COMMITTING.named_in(text)


def _takes_back(name: str) -> bool:
    """Whether a control called *name* takes an act back. The word for it stands right at the act,
    and any other act in the name wins: "Delete Undo" and "Delete (cannot undo)" delete."""
    said = " ".join(_folded(name).replace(":", " ").split())
    for undone in _UNDONE_FIRST:
        rest = said[len(undone) :]
        if said.startswith(undone) and not rest[:1].isalnum() and not _COMMITTING.named_in(rest):
            return True
    around = (said.replace(undone, "\n", 1) for undone in _UNDONE if undone in said)
    return any(not _COMMITTING.named_in(rest) for rest in around)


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
    if _named(name) in _THINGS or not tells_of_an_act(name) or _takes_back(name):
        return False
    return _ACTING.named_in(name) or not _only_speaks(name)


def commits_first(name: str) -> bool:
    """Whether a long *name* starts with such an act, or ends with it where the act comes last: it
    names what it does it to, and is no title that only speaks of it."""
    first, last = (_BUY_OPENS, _BUY_CLOSES) if _priced(name) else (_ACT_OPENS, _ACT_CLOSES)
    return commits(name) and (first.opens(name) or last.closes(name))


def begins_with_an_act(name: str) -> bool:
    """Whether *name*, of any length, is such an act by itself or :func:`commits_first`."""
    return commits_first(name) or (commits(name) and _named(name) in _BY_ITSELF)


def sends(name: str) -> bool:
    """Whether a control called *name* sends off what is written beside it."""
    return commits(name) and _SENDING.named_in(name)


def begins_with_a_sending(name: str) -> bool:
    """:func:`begins_with_an_act`, where that act is a sending. In "Delete post" it is not."""
    first = (_named(name) in _BY_ITSELF or _ACT_OPENS.opens(name)) and _SENDING.opens(name)
    return commits(name) and (first or (_ACT_CLOSES.closes(name) and _SENDING.closes(name)))


def is_trash(name: str) -> bool:
    """Whether *name* is what the place of deleted things is called, alone or with a count that
    stands apart from it: "Trash (3)", "Trash 1,234", "Trash 1,00,000", "Trash 99+". With a date, or
    a digit of its own ("Trash2"), it is another name, and a folder "bin" holds programs."""
    words = _folded(name).replace("(", " ").replace(")", " ").split()
    called = [*takewhile(lambda word: not any(map(str.isdecimal, word)), words)]
    # The last group of a count has three digits, also where spaces stand between them. A date's not.
    *groups, last = ",".join(words[len(called) :]).strip("+").replace(".", ",").split(",")
    counts = all(map(str.isdecimal, (*groups, last))) and (len(last) == 3 or not groups)
    known = " ".join(called) in _TRASH and not name.lstrip().startswith("bin")
    return known and (counts or called == words)


def only_answers(name: str) -> bool:
    """Whether a control called *name* says yes to what stands elsewhere in its window."""
    return _whole(name) in _ANSWERS - _STEPS


def control_refused(name: str) -> bool:
    """Whether a control called *name* is one no run presses."""
    return (
        _whole(name) in _ANSWERS
        or not _CONTROL_WORDS.isdisjoint(_words(name))
        or names_hard_act(name)
        or commits(name)
    )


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
    "begins_with_a_sending",
    "begins_with_an_act",
    "commits",
    "commits_first",
    "control_refused",
    "is_trash",
    "names_hard_act",
    "only_answers",
    "runs_together",
    "sends",
    "tells_of_an_act",
]
