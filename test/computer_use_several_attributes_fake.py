"""``AXUIElementCopyMultipleAttributeValues`` for the fake frameworks of ``test_computer_use_ffi``.

It answers as macOS does: an array that owns its values, with an ``AXValue`` of kind 5 for an
attribute that failed, and an app that does not answer fails the request as a whole. Each value is
read through the fake's own ``AXUIElementCopyAttributeValue``, so what a test puts in its place
answers here too. Those reads stand in the journal behind the request that they belong to, and
:func:`requests` tells them from reads that the app was asked one by one. What an app gives in
another form here than alone stands in ``at_once``, by element and attribute.

It is a plain module, not a conftest, and it imports nothing from the file that installs it.
"""

from __future__ import annotations

import ctypes
from typing import Any, Callable

ONE = "AXUIElementCopyAttributeValue"
SEVERAL = "AXUIElementCopyMultipleAttributeValues"
#: ``kAXErrorCannotComplete``: no answer came, so there is none for any of the attributes.
_CANNOT_COMPLETE = -25204
_ARRAY, _ERROR_KIND = 19, 5


def copy_several(ax: Any) -> "Callable[[Any, Any, Any, Any], int]":
    """The function for the fake *ax*."""
    ax.at_once = {}

    def copy(elem: Any, names: Any, options: Any, out_ref: Any) -> int:
        keys, since = ax.heap.payload(names), (len(ax.heap.created), len(ax.heap.released))
        asked = tuple(ax.heap.payload(key) for key in keys)
        ax.calls.append((SEVERAL, (ax._id(elem), asked)))
        assert options == 0, "one attribute that fails must not end the answer"
        values: "list[int]" = []
        for key in keys:
            one, at = ctypes.c_void_p(), (ax._id(elem), ax.heap.payload(key))
            err = ax.AXUIElementCopyAttributeValue(elem, key, ctypes.byref(one))
            if err == _CANNOT_COMPLETE:
                _let_go(ax.heap, values, since)
                return err
            if at in ax.at_once and not err:
                _let_go(ax.heap, [one.value or 0], since)
                one.value = ax.heap.new(*ax.heap.objects[ax.at_once[at]])
            values.append(ax.ax_value(_ERROR_KIND, err) if err else one.value or 0)
        out_ref._obj.value = ax.heap.new(_ARRAY, values)
        ax.heap.owned[out_ref._obj.value] = values, since
        return 0

    return copy


def release_owned(heap: Any, handle: int) -> None:
    """What *handle* owns goes with it. A value that nobody kept is gone: a later use finds none."""
    if handle in heap.owned and _gone(heap, handle, heap.owned[handle][1]):
        _let_go(heap, *heap.owned.pop(handle))


def _let_go(heap: Any, values: "list[int]", since: "tuple[int, int]") -> None:
    for value in values:
        heap.released.append(value)
        if _gone(heap, value, since):
            heap.objects.pop(value, None)


def _gone(heap: Any, handle: int, since: "tuple[int, int]") -> bool:
    """Whether *handle* was made after the two journals were *since* long and nobody holds it."""
    made, freed = since
    return 0 < heap.created[made:].count(handle) == heap.released[freed:].count(handle)


def requests(calls: "list[tuple[str, tuple]]") -> "list[tuple[int, tuple[str, ...]]]":
    """What the app was asked, in order: each element and the attributes of that request, or what
    else it was asked for (``actions``, ``settable``)."""
    out: "list[tuple[int, tuple[str, ...]]]" = []
    within: "list[tuple[str, tuple]]" = []
    for call in calls:
        name, args = call
        if call in within:
            del within[: within.index(call) + 1]
        elif name == SEVERAL:
            out.append(args)
            within = [(ONE, (args[0], attribute)) for attribute in args[1]]
        elif name == ONE:
            out.append((args[0], (args[1],)))
        elif name == "AXUIElementCopyActionNames":
            out.append((args[0], ("actions",)))
        elif name == "AXUIElementIsAttributeSettable":
            out.append((args[0], ("settable",)))
    return out
