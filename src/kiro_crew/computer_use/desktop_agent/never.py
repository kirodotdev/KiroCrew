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

The lists are strict on purpose: a word in them that means something harmless costs the
person speed and nothing else. They hold the languages the dashboard speaks. A control
named in another language is still judged by the decision model, which fails closed.
"""

from __future__ import annotations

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
    "uk": (
        "надіслати, опублікувати, відповісти, переслати, поділитися, запросити, купити, "
        "замовити, оплатити, оплата, підписатися, пожертвувати, переказати, забронювати, "
        "видалити, стерти, вилучити, кошик, смітник, скасувати зміни, відкинути, не зберігати, "
        "скинути, відновити, перезаписати, замінити все, очистити, увійти, вийти, "
        "зареєструватися, пароль, дозволити, довіряти, встановити, установити, прийняти, "
        "підтвердити, вимкнути, перезавантажити, завершити"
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
    "так продовжити далі застосувати готово "
    "evet tamam devam uygula ठीक हाँ हां जारी ঠিক হ্যাঁ চালিয়ে".split()
)

#: Words that end a run on a control and mean nothing in a request.
_CONTROL_WORDS: frozenset[str] = frozenset(
    "archive bin block report call dial facetime join leave follow like record print eject "
    "merge approve deploy run execute import export upload disconnect disable enable".split()
)

#: The first code point past Latin, Greek and Cyrillic. Below it a word stands between
#: characters that are no letters; above it (Chinese, Japanese, Korean, Hindi, Bengali)
#: words run together or carry marks that are no letters, so a term is looked for anywhere.
_WORDLESS_FROM = 0x0590

_WORD_TERMS: frozenset[tuple[str, ...]]
_ANYWHERE_TERMS: tuple[str, ...]


def _words(text: str) -> tuple[str, ...]:
    """*text*'s words, folded: runs of letters and digits, an apostrophe or hyphen apart."""
    return tuple("".join(c if c.isalnum() else " " for c in text.casefold()).split())


def _is_wordless(term: str) -> bool:
    return any(ord(c) >= _WORDLESS_FROM and c != "’" for c in term)


_WORD_TERMS = frozenset(
    _words(term) for terms in _ACTS.values() for term in terms if not _is_wordless(term)
)
_ANYWHERE_TERMS = tuple(
    term.casefold() for terms in _ACTS.values() for term in terms if _is_wordless(term)
)
_LONGEST = max(len(term) for term in _WORD_TERMS)


def names_hard_act(text: str) -> bool:
    """Whether *text* names an act a fast run never does."""
    folded = text.casefold()
    if any(term in folded for term in _ANYWHERE_TERMS):
        return True
    words = _words(text)
    return any(
        words[start : start + size] in _WORD_TERMS
        for start in range(len(words))
        for size in range(1, _LONGEST + 1)
    )


def control_refused(name: str) -> bool:
    """Whether a control called *name* is one no run presses."""
    whole = " ".join(name.casefold().split()).rstrip(".…!")
    return whole in _ANSWERS or not _CONTROL_WORDS.isdisjoint(_words(name)) or names_hard_act(name)


def app_refused(*, name: str, bundle_id: str) -> bool:
    """Whether the app called *name*, with *bundle_id* when known, is one no run works in."""
    return (
        bundle_id.casefold() in APPS
        or name.strip().casefold() in APP_NAMES
        or launch_macos.is_terminal(name, bundle_id)
    )


__all__ = ["APPS", "APP_NAMES", "app_refused", "control_refused", "names_hard_act"]
