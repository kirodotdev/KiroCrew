"""Several attributes of an element in one request, in :mod:`kiro_crew.computer_use.macos_ffi`.

A walk reads about fourteen attributes of each element, and one request for each was most of its
time. :class:`AttributeBatch` asks for them at once (``AXUIElementCopyMultipleAttributeValues``).
No typed reader knows of it: during the visit ``macos_ffi_ax.ax_attr`` takes a value from the
answer and sends nothing, so an attribute means the same whichever way it was read.

**An answer is good for one visit of one element.** Whoever asked lets go of it when the visit ends
(:meth:`AttributeBatch.drop`), so that each read before and after an act asks the app. Until then
the element is held too, since macOS gives the address of a freed one to the next.

An attribute that the answer does not settle is read by a request of its own: one with an error
other than "this element has none", and one of a type that its reader does not take
(:func:`_taken`), a null for one. An app can give a value in another form here than alone. So is
every attribute when the request was refused. Nothing is sent for ``AX_NOT_GRANTED``.

:mod:`kiro_crew.computer_use.macos_ffi` stays the import path and the patch surface for every name
defined here.
"""

from __future__ import annotations

import ctypes
from ctypes import c_int32, c_void_p
from typing import Any

from kiro_crew.computer_use.macos_ffi_ax import (
    _ASKED,
    _READ_SCOPE,
    AX_NOT_GRANTED,
    _timed_call,
    ax_read_scope,
    ax_read_timed_out,
    release_all,
    retain,
)
from kiro_crew.computer_use.macos_ffi_bind import (
    AX_ERR_ATTRIBUTE_UNSUPPORTED,
    AX_ERR_NO_VALUE,
    AX_ERR_SUCCESS,
    K_AX_VALUE_AX_ERROR,
    _frameworks,
    type_ids,
)
from kiro_crew.computer_use.macos_ffi_cf import cf_is, cf_string
from kiro_crew.computer_use.types import (
    AX_CHILD_ATTRIBUTES,
    AX_ENABLED,
    AX_EXPANDED,
    AX_POSITION,
    AX_SELECTED,
    AX_SIZE,
    AX_TITLE_UI_ELEMENT,
    AX_VALUE,
)

#: After so many requests in a row that got no answer, each attribute is read alone.
MOST_REFUSED = 3
#: The two errors that say that an element has no such attribute, or nothing in it.
_HAS_NONE = (AX_ERR_ATTRIBUTE_UNSUPPORTED, AX_ERR_NO_VALUE)


def _taken() -> "dict[str, tuple[int, ...]]":
    """The types that the readers of an attribute take, for each one that is not just a text."""
    kinds = type_ids()
    truth = (kinds.boolean, kinds.number)
    return {
        AX_VALUE: (kinds.string, *truth),
        **dict.fromkeys((AX_ENABLED, AX_SELECTED, AX_EXPANDED), truth),
        **dict.fromkeys((AX_POSITION, AX_SIZE), (kinds.ax_value,)),
        **dict.fromkeys(AX_CHILD_ATTRIBUTES, (kinds.array,)),
        AX_TITLE_UI_ELEMENT: (kinds.ax_element,),
    }


class AttributeBatch:
    """The requests of one walk, or of one look at one element, and the answer to the last."""

    __slots__ = ("_element", "_lists", "_names", "_refused", "_takes", "_values")

    def __init__(self) -> None:
        self._element: Any = None
        self._values: Any = None
        self._names: "tuple[str, ...]" = ()
        #: Each list of names asked for so far, as a CFArray and then the CFStrings in it: every
        #: element of a walk gets one of a few. Empty for one that macOS could not make.
        self._lists: "dict[tuple[str, ...], list[Any]]" = {}
        self._refused = 0
        self._takes = _taken()

    def ask(self, elem: Any, names: "tuple[str, ...]") -> bool:
        """Ask *elem* for *names* in one request. True when ``ax_attr`` has the answer now.

        The answer before this one is let go of first. A request that ran out its time ends the
        read scope, as any read does. One that is refused at once does not: an app that takes no
        such request can still answer each attribute alone.
        """
        self.drop()
        if not elem or elem is AX_NOT_GRANTED or ax_read_timed_out():
            return False
        wanted = self._list_of(names) if self._refused < MOST_REFUSED else []
        if not wanted:
            return False
        libs, out, outer = _frameworks(), c_void_p(), _READ_SCOPE.get()
        send = libs.ax.AXUIElementCopyMultipleAttributeValues
        with ax_read_scope() as own:
            err = _timed_call(send, elem, wanted[0], 0, ctypes.byref(out))
        if own.timed_out and outer is not None:
            outer.timed_out = True
        values = out.value if err == AX_ERR_SUCCESS else None
        count = int(libs.cf.CFArrayGetCount(values)) if cf_is(values, type_ids().array) else -1
        if count != len(names):
            release_all([values])
            self._refused += 1
            return False
        self._refused = 0
        self._element, self._values, self._names = retain(elem), values, names
        _ASKED.set(self._answer)
        return True

    def drop(self) -> None:
        """Let go of the answer, and of the element that gave it."""
        if self._element is None:
            return
        _ASKED.set(None)
        held = [self._values, self._element]
        self._element = self._values = None
        release_all(held)

    def close(self) -> None:
        """:meth:`drop`, and no more requests: the names go too."""
        self.drop()
        for made in self._lists.values():
            release_all(made)
        self._lists = {}

    def _answer(self, elem: Any, name: str) -> "tuple[Any, int] | None":
        """``ax_attr`` of *name* out of the answer, or ``None`` when it takes a request."""
        address = elem.value if isinstance(elem, c_void_p) else elem
        if address != self._element or name not in self._names:
            return None
        libs, kinds = _frameworks(), type_ids()
        value = libs.cf.CFArrayGetValueAtIndex(self._values, self._names.index(name))
        kind = int(libs.cf.CFGetTypeID(value)) if value else 0
        if kind == kinds.ax_value and int(libs.ax.AXValueGetType(value)) == K_AX_VALUE_AX_ERROR:
            err = c_int32()
            libs.ax.AXValueGetValue(value, K_AX_VALUE_AX_ERROR, ctypes.byref(err))
            return (None, int(err.value)) if err.value in _HAS_NONE else None
        if kind not in self._takes.get(name, (kinds.string,)):
            return None
        return libs.cf.CFRetain(value), AX_ERR_SUCCESS

    def _list_of(self, names: "tuple[str, ...]") -> "list[Any]":
        """*names* as the CFArray that the request takes, and what it holds."""
        made = self._lists.get(names)
        if made is None:
            made = []
            for name in names:
                with cf_string(name) as text:
                    made.append(retain(text))
            if all(made):
                array = (c_void_p * len(made))(*made)
                made.insert(0, _frameworks().cf.CFArrayCreate(None, array, len(names), None))
            if not all(made):
                release_all(made)
                made = []
            self._lists[names] = made
        return made
