"""A save of the document that is open: what asks an app for it, and what shows that it was done.

An app says nothing when it has saved, so the reply of the action that asked for it says what the
window tells. Many put a mark before or behind the name of a document that has changes and take it
away once they are in the file. Where no such mark went, the reply says that nothing shows it: a
key that was sent is no file that was saved.
"""

from __future__ import annotations

from typing import Final

from kiro_crew.computer_use import keymap
from kiro_crew.computer_use.backend import platform_id_for_current_os
from kiro_crew.computer_use.types import PLATFORM_MACOS

#: What a button or an entry of a menu is called, whole, that saves the document it stands with.
_NAMES: Final = frozenset(
    name.strip()
    for name in (
        "save, save now, save file, save document, save changes, 保存, 存储, 储存, 儲存, 保存文件, "
        "保存更改, 存储更改, 上書き保存, 저장, 저장하기, guardar, guardar cambios, enregistrer, "
        "enregistrer les modifications, sichern, speichern, änderungen speichern, salva, registra, "
        "salva modifiche, salvar, salvar alterações, guardar alterações, сохранить, "
        "сохранить изменения, kaydet, değişiklikleri kaydet, सहेजें, सेव करें, সংরক্ষণ করুন, সেভ করুন"
    ).split(",")
)
_MARKS: Final = "*•●"

SAVED: Final = "The save was done: the title marks no unsaved change any more."
NOT_SHOWN: Final = "The app was asked to save, and nothing shows that it did."


def is_name(name: str) -> bool:
    """Whether a control called *name* does no more than save what is open: "Save As…" asks for
    another file, and "Don't Save" and "Save and Send" do something else."""
    return " ".join(name.casefold().split()).rstrip(".…") in _NAMES


def is_key(key: str) -> bool:
    """Whether *key* is the one that saves in nearly every app: Command-S as the driver of macOS
    sends it, where Control-S is another key, and Control-S elsewhere."""
    try:
        spec = keymap.parse_spec(key)
        if platform_id_for_current_os() == PLATFORM_MACOS:
            return keymap.parse_key(key) == (keymap.KEYCODES["s"], keymap.FLAG_COMMAND)
    except keymap.KeyParseError:
        return False  # refused where it would be sent
    return spec.key == "s" and spec.modifiers == {"ctrl"}  # which "cmd" is read as too


def told(before: str, after: str) -> str:
    """What the title of a window *before* and *after* it was asked to save tells of that."""
    gone = _marked(before) and not _marked(after)
    return SAVED if gone and bare(before) == bare(after) else NOT_SHOWN


def _marked(title: str) -> bool:
    return bare(title) != " ".join(title.split())


def bare(title: str) -> str:
    """*title* without the mark for unsaved changes: at the start or the end of a word of it, as in
    ``*list.txt`` and ``list.txt* - Editor``. "2*3.txt" has none."""
    return " ".join(filter(None, (word.strip(_MARKS) for word in title.split())))


__all__ = ["NOT_SHOWN", "SAVED", "bare", "is_key", "is_name", "told"]
