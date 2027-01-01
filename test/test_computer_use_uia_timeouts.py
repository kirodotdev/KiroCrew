"""The Windows UI Automation client bounds each call where the system supports it.

The client, and the two ways a timeout is read:

* **The client.** ``windows_ffi.automation`` builds ``CUIAutomation8`` as
  ``IUIAutomation2`` and sets its connection and transaction timeouts, so no call into a
  provider waits past ``UIA_TRANSACTION_TIMEOUT_MS``. Where that pair does not answer,
  the client is ``CUIAutomation`` as ``IUIAutomation`` with UI Automation's defaults,
  and no ``IUIAutomation2`` slot is ever resolved on it.
* **A read that times out** (resolving the window, a cache refresh, a live property, a
  pattern lookup, a pre-read, the enabled read and a scroll's position reads) comes
  before anything is sent, so it raises ``UiaTimedOut`` and the call is refused as not
  responding. Three reads follow an action instead: whether a field that took the focus
  masks its value, where the call is refused all the same, as no key was sent; a scroll's
  position after a page, where the scroll reports that the app stopped answering; and what
  a drop-down shows after a write, where nothing is said of it.
* **An action that times out** (``Invoke``, ``SetValue``, ``Scroll``...) may have landed,
  so it ends the ladder with an ok result whose Effect carries the ``timed_out`` reason.

A read can wait that long for the app, and a person can press Stop meanwhile, so each
action asks for a Stop after the last read before it.

Runs on every platform: ``ole32`` and every vtable call are fakes, so no COM object is
ever dereferenced.
"""

from __future__ import annotations

import ctypes
import logging
import threading
from contextlib import contextmanager, nullcontext
from ctypes import wintypes
from dataclasses import replace
from typing import Any, Callable, Iterator

import pytest

from kiro_crew.computer_use import (
    disabled_windows,
    effect,
    served_call,
    snapshot_windows,
    stuck_windows,
    windows_desktop,
    windows_ffi,
)
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    READBACK_TIMED_OUT,
    AppRef,
    ClickRequest,
    ComputerUseUnsupported,
    EffectFact,
    ElementRec,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend
from kiro_crew.testing.clock import ManualClock

_TIMEOUT = windows_ffi.UIA_E_TIMEOUT
_E_FAIL = -2147467259
_E_NOINTERFACE = -2147467262  # 0x80004002
_REGDB_E_CLASSNOTREG = -2147221164  # 0x80040154
#: The class and interface each ``CoCreateInstance`` asks for, as the GUID strings.
_BOUNDED = ("{e22ad333-b25f-460c-83d0-0581107395c9}", "{34723aff-0c9d-49d0-9896-7ab52df8cd8a}")
_PLAIN = ("{ff48dba4-60ef-4201-aa87-54103eef594e}", "{30cbe57d-d9d0-452a-ab13-7ac5ac4825ee}")
_APP = AppRef(name="pad", pid=8, bundle_id="pad.exe", window_id=0x4D0, window_title="Pad")
_REC = ElementRec(index=3, role="Button", title="Go")
_NOT_RESPONDING = stuck_windows.ERR_NOT_RESPONDING.format(app="pad.exe")
_TIMED_OUT_FACT = EffectFact(readback=READBACK_TIMED_OUT, same_handle=False)


def _value(ptr: Any) -> Any:
    return ptr.value if isinstance(ptr, ctypes.c_void_p) else ptr


class _Com:
    """A fake vtable: each method answers from *answers*, every call is recorded.

    An answer is an HRESULT, or a callable taking the call's arguments and returning
    one, which is where an out parameter gets written.
    """

    def __init__(self, monkeypatch, **answers: "int | Callable[..., int]") -> None:
        self.answers = answers
        self.calls: list[tuple[Any, str]] = []
        self.interfaces: list[str] = []
        self.released: list[Any] = []
        monkeypatch.setattr(windows_ffi, "vcall", self.vcall)
        monkeypatch.setattr(windows_ffi, "release", lambda p: self.released.append(_value(p)))

    def vcall(self, ptr: Any, interface: str, method: str) -> Callable[..., int]:
        def call(*args: Any) -> int:
            self.calls.append((_value(ptr), method))
            self.interfaces.append(interface)
            answer = self.answers.get(method, windows_ffi.S_OK)
            return answer(*args) if callable(answer) else answer

        return call

    def methods(self) -> list[str]:
        return [method for _, method in self.calls]


def _out(value: Any, hr: int = windows_ffi.S_OK) -> Callable[..., int]:
    """An answer that writes *value* to the call's last (out) argument."""

    def answer(*args: Any) -> int:
        args[-1]._obj.value = value
        return hr

    return answer


# ── The client ──


class _Ole32:
    """A fake ``ole32`` whose ``CoCreateInstance`` answers by the class and interface asked.

    ``_guid`` parses the class, then the interface, right before each create, so the
    last two strings parsed name the pair. An unlisted pair answers ``S_OK`` with its
    address from :data:`addresses`.
    """

    def __init__(self) -> None:
        self.guids: list[str] = []
        self.created: list[tuple[str, str]] = []
        self.answers: dict[tuple[str, str], tuple[int, int]] = {}
        self.addresses = {_BOUNDED: 0x7700, _PLAIN: 0x7701}

    def CLSIDFromString(self, text, out):  # noqa: N802 - the native name
        self.guids.append(text)
        return windows_ffi.S_OK

    def CoCreateInstance(self, clsid, outer, context, iid, out):  # noqa: N802
        pair = (self.guids[-2], self.guids[-1])
        self.created.append(pair)
        hr, address = self.answers.get(pair, (windows_ffi.S_OK, self.addresses[pair]))
        out._obj.value = address
        return hr


class TestTheClientIsBounded:
    @pytest.fixture
    def ole32(self, monkeypatch) -> _Ole32:
        fake = _Ole32()
        monkeypatch.setattr(windows_ffi, "_libraries", lambda: {"ole32": fake})
        monkeypatch.setattr(windows_ffi, "_ensure_apartment", lambda: None)
        monkeypatch.setattr(windows_ffi._thread_state, "automation", None, raising=False)
        monkeypatch.setattr(windows_ffi, "_clients", [])
        return fake

    def test_it_is_cuiautomation8_asked_for_iuiautomation2(
        self, monkeypatch, ole32, caplog
    ) -> None:
        com = _Com(monkeypatch)
        caplog.set_level(logging.WARNING, logger=windows_ffi.logger.name)
        client = windows_ffi.automation()
        assert client.value == 0x7700
        assert ole32.created == [_BOUNDED], "the fallback was asked for as well"
        assert (windows_ffi.CLSID_CUIAutomation8_STR, windows_ffi.IID_IUIAutomation2_STR) == (
            _BOUNDED
        )
        assert com.calls == [
            (0x7700, "put_ConnectionTimeout"),
            (0x7700, "put_TransactionTimeout"),
        ]
        assert windows_ffi._is_iuiautomation2(client)
        assert [r for r in caplog.records if r.name == windows_ffi.logger.name] == []

    def test_both_timeouts_are_set_in_milliseconds(self, monkeypatch, ole32) -> None:
        put: list[tuple[str, int]] = []
        _Com(
            monkeypatch,
            put_ConnectionTimeout=lambda client, ms: put.append(("connection", ms)) or 0,
            put_TransactionTimeout=lambda client, ms: put.append(("transaction", ms)) or 0,
        )
        windows_ffi.automation()
        assert put == [("connection", 2000), ("transaction", 5000)]
        assert (windows_ffi.UIA_CONNECTION_TIMEOUT_MS, windows_ffi.UIA_TRANSACTION_TIMEOUT_MS) == (
            2000,
            5000,
        )

    def test_a_failed_put_is_logged_and_the_client_kept(self, monkeypatch, ole32, caplog) -> None:
        """The client still carries the interface's own defaults, which bound a call."""
        _Com(monkeypatch, put_TransactionTimeout=_E_FAIL)
        caplog.set_level(logging.WARNING, logger=windows_ffi.logger.name)
        assert windows_ffi.automation().value == 0x7700
        assert any("put_TransactionTimeout" in r.getMessage() for r in caplog.records)

    @pytest.mark.parametrize(
        ("hr", "address"),
        [(_E_NOINTERFACE, 0), (_REGDB_E_CLASSNOTREG, 0), (windows_ffi.S_OK, 0)],
        ids=["no-interface", "class-not-registered", "ok-with-no-object"],
    )
    def test_where_the_pair_does_not_answer_the_client_is_cuiautomation(
        self, monkeypatch, ole32, hr, address
    ) -> None:
        """Computer use keeps working there, with UI Automation's own defaults."""
        com = _Com(monkeypatch)
        ole32.answers[_BOUNDED] = (hr, address)
        client = windows_ffi.automation()
        assert client.value == 0x7701
        assert ole32.created == [_BOUNDED, _PLAIN]
        assert (windows_ffi.CLSID_CUIAutomation_STR, windows_ffi.IID_IUIAutomation_STR) == _PLAIN
        assert com.methods() == [], "a timeout was put on a client that has no such slot"
        assert not windows_ffi._is_iuiautomation2(client)
        assert windows_ffi._clients == [client]

    def test_the_fallback_is_logged_once_per_process_with_its_hresult(
        self, monkeypatch, ole32, caplog
    ) -> None:
        _Com(monkeypatch)
        ole32.answers[_BOUNDED] = (_E_NOINTERFACE, 0)
        caplog.set_level(logging.WARNING, logger=windows_ffi.logger.name)
        windows_ffi.automation()
        # The same worker after a backend swap builds its own client.
        windows_ffi.release_all_clients()
        windows_ffi.automation()
        # So does another worker, whose thread has no state of the first one's.
        worker = threading.Thread(target=windows_ffi.automation)
        worker.start()
        worker.join(timeout=10)
        assert not worker.is_alive()
        assert ole32.created == [_BOUNDED, _PLAIN] * 3
        warnings = [r for r in caplog.records if r.name == windows_ffi.logger.name]
        assert len(warnings) == 1, [r.getMessage() for r in warnings]
        assert "0x80004002" in warnings[0].getMessage()

    def test_no_iuiautomation2_slot_resolves_on_the_fallback_client(self, ole32) -> None:
        """Its table ends at slot 57, so slots 61 and 63 would read past its end.

        The client here is real memory with a table of empty slots, so a resolution
        that got past the check would read harmless zeros rather than fault.
        """
        table = (ctypes.c_void_p * 64)()
        obj = ctypes.c_void_p(ctypes.addressof(table))
        ole32.addresses[_PLAIN] = ctypes.addressof(obj)
        ole32.answers[_BOUNDED] = (_E_NOINTERFACE, 0)
        client = windows_ffi.automation()
        for method in ("put_ConnectionTimeout", "put_TransactionTimeout"):
            with pytest.raises(ComputerUseUnsupported, match="needs an IUIAutomation2 client"):
                windows_ffi.vcall(client, "IUIAutomation2", method)

    def test_the_fallback_client_still_walks_and_invokes(self, monkeypatch, ole32) -> None:
        ole32.answers[_BOUNDED] = (_E_NOINTERFACE, 0)

        def refresh(parent, cache, out):
            out._obj.value = 0x310 if _value(parent) == 0x100 else 0x320
            return windows_ffi.S_OK

        def children(updated, out):
            # The root's refreshed element has one child; the child is a leaf.
            out._obj.value = 0x500 if _value(updated) == 0x310 else 0
            return windows_ffi.S_OK

        com = _Com(
            monkeypatch,
            ElementFromHandle=_out(0x100),
            CreateCacheRequest=_out(0x200),
            BuildUpdatedCache=refresh,
            GetCachedChildren=children,
            get_Length=_out(1),
            GetElement=_out(0x600),
            GetCurrentPattern=_out(0x400),
        )
        root = windows_ffi.element_from_hwnd(0x4D0)
        walk = windows_ffi.walk_bounded(
            root,
            windows_ffi.create_cache_request(),
            max_nodes=10,
            max_depth=4,
            max_children_per_node=8,
        )
        assert [_value(e) for e in walk.elements] == [0x600]
        assert not walk.truncated
        assert windows_ffi.invoke_element(walk.elements[0]) == windows_ffi.S_OK
        assert (0x7701, "ElementFromHandle") in com.calls
        assert (0x7701, "CreateCacheRequest") in com.calls
        assert (0x400, "Invoke") in com.calls
        assert "IUIAutomation2" not in com.interfaces

    def test_when_neither_client_answers_both_hresults_are_named(self, monkeypatch, ole32) -> None:
        _Com(monkeypatch)
        ole32.answers[_BOUNDED] = (_E_NOINTERFACE, 0)
        ole32.answers[_PLAIN] = (_REGDB_E_CLASSNOTREG, 0)
        with pytest.raises(ComputerUseUnsupported) as raised:
            windows_ffi.automation()
        assert "0x80004002" in str(raised.value)
        assert "0x80040154" in str(raised.value)
        assert windows_ffi._clients == []
        assert getattr(windows_ffi._thread_state, "automation", None) is None

    def test_the_two_setters_sit_at_their_type_library_slots(self) -> None:
        """Their getters sit beside them, so a wrong index would read, not set."""
        assert windows_ffi._VTABLE[("IUIAutomation2", "put_ConnectionTimeout")] == (
            61,
            ctypes.c_long,
            [wintypes.DWORD],
        )
        assert windows_ffi._VTABLE[("IUIAutomation2", "put_TransactionTimeout")] == (
            63,
            ctypes.c_long,
            [wintypes.DWORD],
        )

    def test_the_timeout_hresult_is_the_signed_uia_e_timeout(self) -> None:
        assert windows_ffi.UIA_E_TIMEOUT & 0xFFFFFFFF == 0x80131505
        # A Windows ``c_long`` is 32 bits on both bitnesses, as ``c_int32`` is everywhere.
        assert windows_ffi.UIA_E_TIMEOUT == ctypes.c_int32(0x80131505).value


# ── Reads that time out raise ──


class TestAReadThatTimesOutRaises:
    def test_resolving_the_window(self, monkeypatch) -> None:
        _Com(monkeypatch, ElementFromHandle=_TIMEOUT)
        monkeypatch.setattr(windows_ffi, "held_automation", lambda: nullcontext("CLIENT"))
        with pytest.raises(windows_ffi.UiaTimedOut):
            windows_ffi.element_from_hwnd(0x4D0)

    def test_a_window_that_fails_otherwise_is_still_unsupported(self, monkeypatch) -> None:
        _Com(monkeypatch, ElementFromHandle=_E_FAIL)
        monkeypatch.setattr(windows_ffi, "held_automation", lambda: nullcontext("CLIENT"))
        with pytest.raises(ComputerUseUnsupported) as raised:
            windows_ffi.element_from_hwnd(0x4D0)
        assert not isinstance(raised.value, windows_ffi.UiaTimedOut)

    def test_a_live_property_and_the_secure_read_built_on_it(self, monkeypatch) -> None:
        """A timed-out secure read is not an answer: the call is refused instead."""
        _Com(monkeypatch, GetCurrentPropertyValueEx=_TIMEOUT)
        monkeypatch.setattr(windows_ffi, "_variant", _fake_variant)
        with pytest.raises(windows_ffi.UiaTimedOut):
            windows_ffi.prop_value_ex("E", windows_ffi.UIA_IsPasswordPropertyId)
        with pytest.raises(windows_ffi.UiaTimedOut):
            windows_ffi.is_secure_element("E")
        with pytest.raises(windows_ffi.UiaTimedOut):
            snapshot_windows._secure_for_role("E", "Text")

    def test_the_enabled_read_is_not_passed_over_as_unreadable(self, monkeypatch) -> None:
        """Every other failed read sends the call; one that got no answer must not."""
        _Com(monkeypatch, GetCurrentPropertyValueEx=_TIMEOUT)
        monkeypatch.setattr(windows_ffi, "_variant", _fake_variant)
        with pytest.raises(windows_ffi.UiaTimedOut):
            disabled_windows.reports_disabled("E")
        _Com(monkeypatch, GetCurrentPropertyValueEx=_E_FAIL)
        assert disabled_windows.reports_disabled("E") is False

    @pytest.mark.parametrize(
        "answers",
        [
            {"GetCurrentPattern": _TIMEOUT},
            {"GetCurrentPattern": _out(0x6000), "get_CurrentVerticalScrollPercent": _TIMEOUT},
        ],
        ids=["pattern", "position"],
    )
    def test_both_halves_of_a_scroll_position_read(self, monkeypatch, answers) -> None:
        """A failed read stays a failed read the scroll names; only a timeout raises."""
        com = _Com(monkeypatch, **answers)
        with pytest.raises(windows_ffi.UiaTimedOut):
            windows_ffi.scroll_percent("E", horizontal=False)
        assert com.released in ([], [0x6000]), "the pattern reference leaked"
        _Com(monkeypatch, GetCurrentPattern=_E_FAIL)
        assert windows_ffi.scroll_percent("E", horizontal=False) == (
            _E_FAIL,
            windows_ffi.UIA_ScrollPatternNoScroll,
        )

    def test_the_focus_read_after_set_focus_answers_false_instead(self, monkeypatch) -> None:
        """It follows the SetFocus request, so raising would claim nothing was sent."""
        _Com(monkeypatch, GetCurrentPropertyValueEx=_TIMEOUT)
        monkeypatch.setattr(windows_ffi, "_variant", _fake_variant)
        assert windows_ffi.element_has_focus("E") is False

    def test_a_pattern_lookup_is_not_read_as_unsupported(self, monkeypatch) -> None:
        """Read as unsupported, it would send the ladder on to a different gesture."""
        _Com(monkeypatch, GetCurrentPattern=_TIMEOUT)
        with pytest.raises(windows_ffi.UiaTimedOut):
            windows_ffi.pattern("E", windows_ffi.UIA_InvokePatternId)
        _Com(monkeypatch, GetCurrentPattern=_E_FAIL)
        assert windows_ffi.pattern("E", windows_ffi.UIA_InvokePatternId) is None

    @pytest.mark.parametrize(
        ("read", "act", "run"),
        [
            (
                "get_CurrentIsReadOnly",
                "SetValue",
                lambda: windows_ffi.set_element_value("E", "text"),
            ),
            (
                "get_CurrentExpandCollapseState",
                "Expand",
                lambda: windows_ffi.expand_element("E", expand=True),
            ),
            (
                "get_CurrentVerticalScrollPercent",
                "Scroll",
                lambda: windows_ffi.scroll_element(
                    "E",
                    horizontal=windows_ffi.ScrollAmount_NoAmount,
                    vertical=windows_ffi.ScrollAmount_LargeIncrement,
                ),
            ),
        ],
    )
    def test_a_pre_read_raises_before_its_action_is_sent(
        self, monkeypatch, read: str, act: str, run: Callable[[], Any]
    ) -> None:
        com = _Com(monkeypatch, GetCurrentPattern=_out(0x6000), **{read: _TIMEOUT})
        with pytest.raises(windows_ffi.UiaTimedOut):
            run()
        assert act not in com.methods()
        assert 0x6000 in com.released, "the pattern reference leaked"

    def test_a_cache_refresh_releases_everything_the_walk_held(self, monkeypatch) -> None:
        """The root's children are walked; the first grandchild refresh times out."""
        children = iter([0x300, 0x301])

        def refresh(parent, cache, out):
            if _value(parent) == "ROOT":
                out._obj.value = 0x100
                return windows_ffi.S_OK
            return _TIMEOUT

        com = _Com(
            monkeypatch,
            BuildUpdatedCache=refresh,
            GetCachedChildren=_out(0x200),
            get_Length=_out(2),
            GetElement=lambda arr, i, out: _out(next(children))(out),
        )
        with pytest.raises(windows_ffi.UiaTimedOut):
            windows_ffi.walk_bounded(
                "ROOT", "CACHE", max_nodes=50, max_depth=5, max_children_per_node=8
            )
        assert sorted(com.released) == [0x100, 0x200, 0x300, 0x301]
        assert len(com.released) == 4, "a reference was released twice"


@contextmanager
def _fake_variant() -> Iterator[Any]:
    yield windows_ffi.VARIANT()


# ── The driver: a read refuses, an action reports ok and timed out ──


@pytest.fixture
def window(monkeypatch) -> list[str]:
    """``addressed`` reduced to its responsiveness checks, yielding element ``"E"``.

    The lookup walk is pinned elsewhere; here the element is found, so what runs is
    the verb's own reads and actions, inside the real ``_answering``. The input desktop is
    unread, as off Windows, so a Windows shard never reads its own session's lock state.
    """
    lookups: list[str] = []

    @contextmanager
    def addressed(app, rec, req, *, for_write: bool = False):
        with snapshot_windows._answering(app):
            lookups.append("E")
            yield "E"

    @contextmanager
    def addressed_chain(app, rec, req):
        with snapshot_windows._answering(app):
            lookups.append("E")
            yield (snapshot_windows.ChainElement("E", rec.index, rec.role, False),)

    monkeypatch.setattr(windows_ffi, "window_is_live", lambda h: True)
    monkeypatch.setattr(windows_ffi, "window_responds", lambda h: True)
    monkeypatch.setattr(windows_desktop, "input_desktop_reachable", lambda: None)
    monkeypatch.setattr(snapshot_windows, "addressed", addressed)
    monkeypatch.setattr(snapshot_windows, "addressed_chain", addressed_chain)
    return lookups


def _press() -> Any:
    return WindowsBackend().click(_APP, _REC, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY))


class TestAnActionThatTimesOutMayHaveLanded:
    def test_an_invoke_ends_the_ladder_ok_and_unconfirmed(self, monkeypatch, window) -> None:
        com = _Com(monkeypatch, GetCurrentPattern=_out(0x6000), Invoke=_TIMEOUT)
        result = _press()
        assert result.ok is True, result.text
        assert result.text == "pressed element 3 via Invoke"
        assert result.effect == _TIMED_OUT_FACT
        assert com.methods().count("GetCurrentPattern") == 1, "the ladder went past Invoke"
        assert effect.resolve(result.effect) == (
            effect.COULD_NOT_CONFIRM,
            effect.REASON_TIMED_OUT,
        )

    def test_a_pattern_lookup_that_times_out_refuses_with_nothing_sent(
        self, monkeypatch, window
    ) -> None:
        """The live ``IsEnabled`` read comes first and answers, then the lookup times
        out and nothing follows it. The VARIANT is faked so the read reaches the fake
        vtable on every host, not only where the real ``oleaut32`` loads."""
        monkeypatch.setattr(windows_ffi, "_variant", _fake_variant)
        com = _Com(monkeypatch, GetCurrentPattern=_TIMEOUT)
        result = _press()
        assert result.ok is False
        assert result.text == _NOT_RESPONDING
        assert com.methods() == [
            "GetCurrentPropertyValueEx",
            "GetCurrentPattern",
        ], "a later rung was tried"
        assert _APP.window_id not in stuck_windows._held

    @pytest.mark.parametrize(
        ("action", "method"),
        [("toggle", "Toggle"), ("select", "Select"), ("collapse", "Collapse")],
    )
    def test_every_named_action(self, monkeypatch, window, action: str, method: str) -> None:
        _Com(
            monkeypatch,
            GetCurrentPattern=_out(0x6000),
            get_CurrentExpandCollapseState=_out(windows_ffi.ExpandCollapseState_Expanded),
            **{method: _TIMEOUT},
        )
        result = WindowsBackend().perform_action(_APP, _REC, action)
        assert result.ok is True, result.text
        assert result.effect == _TIMED_OUT_FACT

    def test_another_failure_still_refuses(self, monkeypatch, window) -> None:
        _Com(monkeypatch, GetCurrentPattern=_out(0x6000), Invoke=_E_FAIL)
        result = _press()
        assert result.ok is False and "0x80004005" in result.text
        assert result.effect is None

    def test_a_set_value(self, monkeypatch, window) -> None:
        _Com(
            monkeypatch,
            GetCurrentPattern=_out(0x6000),
            get_CurrentIsReadOnly=_out(0),
            SetValue=_TIMEOUT,
        )
        monkeypatch.setattr(windows_ffi, "_libraries", lambda: {"oleaut32": _Oleaut()})
        result = WindowsBackend().set_value(_APP, _REC, "hello")
        assert result.ok is True, result.text
        assert result.text == "set element 3"
        assert result.effect == _TIMED_OUT_FACT

    def test_a_set_value_whose_read_only_check_times_out_is_refused(
        self, monkeypatch, window
    ) -> None:
        com = _Com(monkeypatch, GetCurrentPattern=_out(0x6000), get_CurrentIsReadOnly=_TIMEOUT)
        result = WindowsBackend().set_value(_APP, _REC, "hello")
        assert result.ok is False and result.text == _NOT_RESPONDING
        assert "SetValue" not in com.methods()

    def test_a_set_value_whose_drop_down_does_not_say_what_it_shows_is_refused(
        self, monkeypatch, window
    ) -> None:
        def read(element: Any, prop: int, ignore_default: bool, out: Any) -> int:
            return _TIMEOUT if prop == windows_ffi.UIA_ValueValuePropertyId else _E_FAIL

        com = _Com(monkeypatch, GetCurrentPattern=_out(0x6000), GetCurrentPropertyValueEx=read)
        monkeypatch.setattr(windows_ffi, "_variant", _fake_variant)
        result = WindowsBackend().set_value(_APP, replace(_REC, role="ComboBox"), "Rice")
        assert result.ok is False and result.text == _NOT_RESPONDING
        assert "SetValue" not in com.methods()


class _Oleaut:
    @staticmethod
    def SysAllocString(value):  # noqa: N802 - the native name
        return 0x9000

    @staticmethod
    def SysFreeString(bstr):  # noqa: N802
        return None


class TestAScrollThatStopsAnswering:
    """``scroll_windows`` reads the scroller's position once, then each page reads it again
    inside ``scroll_element`` before its ``Scroll``, and it is read once more after the page."""

    @staticmethod
    def _scroll(monkeypatch, reads: "list[int]", scrolls: "list[int]") -> tuple[_Com, Any]:
        """Position reads answer *reads* in order (the first is the pick's), each with another
        position, and pages *scrolls*."""
        read_answers = enumerate(reads)
        scroll_answers = iter(scrolls)

        def percent(pat: Any, out: Any) -> int:
            out._obj.value, hr = next(read_answers)
            return hr

        com = _Com(
            monkeypatch,
            GetCurrentPattern=_out(0x6000),
            get_CurrentVerticalScrollPercent=percent,
            Scroll=lambda pat, h, v: next(scroll_answers),
        )
        monkeypatch.setattr(windows_ffi, "cached_prop", lambda element, prop: True)
        result = WindowsBackend().scroll(_APP, _REC, "down", 3)
        return com, result

    def test_a_page_that_times_out_ends_ok_and_counts_what_was_sent(
        self, monkeypatch, window
    ) -> None:
        ok = windows_ffi.S_OK
        com, result = self._scroll(monkeypatch, [ok] * 4, [ok, _TIMEOUT])
        assert result.ok is True, result.text
        assert result.text == (
            "sent 2 of 3 page(s) down to element 3, then pad.exe stopped answering"
        )
        assert result.effect == _TIMED_OUT_FACT
        assert com.methods().count("Scroll") == 2

    @pytest.mark.parametrize("answered", [2, 3], ids=["after the page", "inside the next one"])
    def test_a_read_that_times_out_after_a_page_was_sent_is_not_a_refusal(
        self, monkeypatch, window, answered: int
    ) -> None:
        ok = windows_ffi.S_OK
        com, result = self._scroll(monkeypatch, [ok] * answered + [_TIMEOUT], [ok])
        assert result.ok is True, result.text
        assert result.text.startswith("sent 1 of 3 page(s)")
        assert result.effect == _TIMED_OUT_FACT
        assert com.methods().count("Scroll") == 1

    def test_a_read_that_times_out_before_the_first_page_refuses(self, monkeypatch, window) -> None:
        com, result = self._scroll(monkeypatch, [windows_ffi.S_OK, _TIMEOUT], [])
        assert result.ok is False and result.text == _NOT_RESPONDING
        assert "Scroll" not in com.methods()

    def test_the_position_read_that_picks_the_scroller_refuses(self, monkeypatch, window) -> None:
        com, result = self._scroll(monkeypatch, [_TIMEOUT], [])
        assert result.ok is False and result.text == _NOT_RESPONDING
        assert "Scroll" not in com.methods()

    def test_the_reading_after_the_last_page_is_not_a_refusal(self, monkeypatch, window) -> None:
        """Every page went out, so "nothing was sent" would be false."""
        ok = windows_ffi.S_OK
        com, result = self._scroll(monkeypatch, [ok] * 6 + [_TIMEOUT], [ok, ok, ok])
        assert result.ok is True, result.text
        assert result.text == "sent 3 page(s) down to element 3, then pad.exe stopped answering"
        assert result.effect == _TIMED_OUT_FACT
        assert com.methods().count("Scroll") == 3
        assert _APP.window_id not in stuck_windows._held


class TestAnEnabledReadThatTimesOut:
    """The enabled read comes before every state-changing call, so its timeout refuses
    the call as not responding, with nothing sent."""

    @pytest.mark.parametrize(
        ("run", "action"),
        [
            (_press, "Invoke"),
            (lambda: WindowsBackend().perform_action(_APP, _REC, "toggle"), "Toggle"),
            (lambda: WindowsBackend().set_value(_APP, _REC, "hello"), "SetValue"),
            (lambda: WindowsBackend().scroll(_APP, _REC, "down", 1), "Scroll"),
        ],
        ids=["press", "toggle", "set-value", "scroll"],
    )
    def test_nothing_is_sent(self, monkeypatch, window, run, action: str) -> None:
        com = _Com(
            monkeypatch,
            GetCurrentPattern=_out(0x6000),
            GetCurrentPropertyValueEx=_TIMEOUT,
            get_CurrentVerticalScrollPercent=_out(10.0),
        )
        monkeypatch.setattr(windows_ffi, "_variant", _fake_variant)
        monkeypatch.setattr(windows_ffi, "cached_prop", lambda element, prop: True)
        result = run()
        assert result.ok is False and result.text == _NOT_RESPONDING
        assert "GetCurrentPropertyValueEx" in com.methods()
        assert action not in com.methods(), f"{action} was sent past a read that timed out"
        assert _APP.window_id not in stuck_windows._held


class TestAStopDuringTheLastReadBeforeAnAction:
    @pytest.mark.parametrize(
        ("action", "run"),
        [
            ("Invoke", _press),
            ("Toggle", lambda: WindowsBackend().perform_action(_APP, _REC, "toggle")),
            ("Select", lambda: WindowsBackend().perform_action(_APP, _REC, "select")),
            ("Expand", lambda: WindowsBackend().perform_action(_APP, _REC, "expand")),
            (
                "SetValue",
                lambda: WindowsBackend().set_value(_APP, replace(_REC, role="ComboBox"), "Rice"),
            ),
            ("Scroll", lambda: WindowsBackend().scroll(_APP, _REC, "down", 1)),
            ("SetFocus", lambda: WindowsBackend().type_text(_APP, _REC, "hi")),
        ],
    )
    def test_the_action_is_not_sent(self, monkeypatch, window, action: str, run) -> None:
        """Run once to count the calls before the action, then stop during the last of them."""
        answers = {
            "GetCurrentPattern": _out(0x6000),
            "get_CurrentIsReadOnly": _out(0),
            "get_CurrentExpandCollapseState": _out(0),
            "get_CurrentVerticalScrollPercent": _out(10.0),
        }
        ManualClock().install(monkeypatch, effect)
        monkeypatch.setattr(windows_ffi, "_libraries", lambda: {"oleaut32": _Oleaut()})
        monkeypatch.setattr(windows_ffi, "_variant", _fake_variant)
        monkeypatch.setattr(windows_ffi, "cached_prop", lambda element, prop: True)
        com = _Com(monkeypatch, **answers)
        run()
        before = com.methods().index(action)
        com = _Com(monkeypatch, **answers)
        stopped = served_call.ServedCall(
            refusal=lambda: "stopped" if len(com.calls) >= before else None
        )
        with served_call.serving(stopped):
            result = run()
        assert (result.ok, result.text) == (False, "stopped")
        assert len(com.calls) == before and action not in com.methods()
        assert com.released.count(0x6000) == com.methods().count("GetCurrentPattern")
        assert _APP.window_id not in stuck_windows._held


class TestAFocusRequestThatTimesOut:
    def test_typing_is_refused_and_focus_may_have_moved(self, monkeypatch, window) -> None:
        _Com(monkeypatch, SetFocus=_TIMEOUT)
        sent: list[str] = []
        monkeypatch.setattr(windows_ffi, "send_text", lambda text: sent.append(text) or 0)
        monkeypatch.setattr(windows_ffi, "dpi_awareness_scope", _null_scope)
        result = WindowsBackend().type_text(_APP, _REC, "hi")
        assert result.ok is False
        assert "0x80131505" in result.text
        assert result.took_focus is None, "the provider may have moved focus"
        assert sent == [], "keystrokes were sent past a focus that did not answer"


@contextmanager
def _null_scope() -> Iterator[None]:
    yield
