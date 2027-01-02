"""Every Windows SDK value the computer-use bindings spell, against the SDK's own number.

A wrong enum value or id is not a crash: UI Automation answers ``S_OK`` for it and does
something else. ``ScrollAmount_LargeIncrement`` spelled 4 sent ``SmallIncrement``, the
arrow-key step, for every page down or right, and each scroll test passed because they
compare the driver's calls against the same constant. So these pins spell the numbers
out, read from where the SDK itself declares them, and a constant the bindings add
without a row here fails until someone looks its value up.

Where the values were read:

* the UI Automation enums, pattern ids and control types: the type library inside
  ``UIAutomationCore.dll`` 7.2.26100.33648 (library ``UIAutomationClient`` 1.0,
  ``{944de083-8fb8-45cf-bcb7-c477acb2f897}``), loaded with ``LoadTypeLibEx`` on a
  Windows host and dumped module by module. Microsoft's ``ScrollAmount`` reference
  page gives the same five values. The property ids are pinned against the same
  library in ``test_computer_use_snapshot_windows.py``;
* the Win32, GDI and GDI+ constants, which no type library carries: Microsoft's API
  reference pages (``MOUSEINPUT``, ``KEYBDINPUT``, ``INPUT``, ``GetSystemMetrics``,
  ``GetAncestor``, ``GetWindow``, Virtual-Key Codes, Process Security and Access
  Rights, ``DPI_AWARENESS_CONTEXT``, ``MONITOR_DPI_TYPE``, ``DWMWINDOWATTRIBUTE``, the
  agent cursor window's calls (Window Styles, Extended Window Styles,
  ``GetWindowLongPtrW``, ``SetWindowPos``, ``ShowWindow``, ``UpdateLayeredWindow``
  and ``BLENDFUNCTION``, ``SetWindowDisplayAffinity``, ``PeekMessageW``,
  ``MsgWaitForMultipleObjects``, ``BITMAPINFOHEADER``, ``CreateDIBSection`` and the
  System Error Codes), GDI+
  ``Status`` and ``EncoderParameterValueType``, and .NET's
  ``System.Drawing.Imaging.PixelFormat``, which carries the GDI+ pixel format numbers),
  and, for each one those pages name without a number, Microsoft's Win32 metadata as
  its ``windows-sys`` bindings publish it.
"""

from __future__ import annotations

import importlib
import string

import pytest

from kiro_crew.computer_use import snapshot_windows, windows_driver, windows_ffi, windows_ffi_com

#: The type library's value for each UI Automation enum member or pattern id the bindings
#: define. ``ToggleState_Indeterminate`` has no row because the walk shows no value for it.
_TYPE_LIBRARY_VALUES = {
    "ScrollAmount_LargeDecrement": 0,
    "ScrollAmount_SmallDecrement": 1,
    "ScrollAmount_NoAmount": 2,
    "ScrollAmount_LargeIncrement": 3,
    "ExpandCollapseState_Collapsed": 0,
    "ExpandCollapseState_Expanded": 1,
    "ExpandCollapseState_PartiallyExpanded": 2,
    "ExpandCollapseState_LeafNode": 3,
    "ToggleState_Off": 0,
    "ToggleState_On": 1,
    "ToggleState_Indeterminate": 2,
    "TreeScope_Element": 1,
    "TreeScope_Children": 2,
    "TreeScope_Descendants": 4,
    "TreeScope_Subtree": 7,
    "AutomationElementMode_Full": 1,
    "UIA_InvokePatternId": 10000,
    "UIA_ValuePatternId": 10002,
    "UIA_ScrollPatternId": 10004,
    "UIA_ExpandCollapsePatternId": 10005,
    "UIA_SelectionItemPatternId": 10010,
    "UIA_TogglePatternId": 10015,
    "UIA_LegacyIAccessiblePatternId": 10018,
}

_ENUM_PREFIXES = (
    "ScrollAmount_",
    "ToggleState_",
    "ExpandCollapseState_",
    "TreeScope_",
    "AutomationElementMode_",
)

#: The type library's ``UIA_ControlTypeIds`` module, all 41 members.
_TYPE_LIBRARY_CONTROL_TYPES = {
    "UIA_ButtonControlTypeId": 50000,
    "UIA_CalendarControlTypeId": 50001,
    "UIA_CheckBoxControlTypeId": 50002,
    "UIA_ComboBoxControlTypeId": 50003,
    "UIA_EditControlTypeId": 50004,
    "UIA_HyperlinkControlTypeId": 50005,
    "UIA_ImageControlTypeId": 50006,
    "UIA_ListItemControlTypeId": 50007,
    "UIA_ListControlTypeId": 50008,
    "UIA_MenuControlTypeId": 50009,
    "UIA_MenuBarControlTypeId": 50010,
    "UIA_MenuItemControlTypeId": 50011,
    "UIA_ProgressBarControlTypeId": 50012,
    "UIA_RadioButtonControlTypeId": 50013,
    "UIA_ScrollBarControlTypeId": 50014,
    "UIA_SliderControlTypeId": 50015,
    "UIA_SpinnerControlTypeId": 50016,
    "UIA_StatusBarControlTypeId": 50017,
    "UIA_TabControlTypeId": 50018,
    "UIA_TabItemControlTypeId": 50019,
    "UIA_TextControlTypeId": 50020,
    "UIA_ToolBarControlTypeId": 50021,
    "UIA_ToolTipControlTypeId": 50022,
    "UIA_TreeControlTypeId": 50023,
    "UIA_TreeItemControlTypeId": 50024,
    "UIA_CustomControlTypeId": 50025,
    "UIA_GroupControlTypeId": 50026,
    "UIA_ThumbControlTypeId": 50027,
    "UIA_DataGridControlTypeId": 50028,
    "UIA_DataItemControlTypeId": 50029,
    "UIA_DocumentControlTypeId": 50030,
    "UIA_SplitButtonControlTypeId": 50031,
    "UIA_WindowControlTypeId": 50032,
    "UIA_PaneControlTypeId": 50033,
    "UIA_HeaderControlTypeId": 50034,
    "UIA_HeaderItemControlTypeId": 50035,
    "UIA_TableControlTypeId": 50036,
    "UIA_TitleBarControlTypeId": 50037,
    "UIA_SeparatorControlTypeId": 50038,
    "UIA_SemanticZoomControlTypeId": 50039,
    "UIA_AppBarControlTypeId": 50040,
}

#: An HRESULT as ctypes returns it from a ``c_long``: the 32-bit code, signed.
_SIGNED = 1 << 32

#: ``(module, name, documented value)`` for every Win32, GDI and GDI+ constant.
_DOCUMENTED = [
    ("windows_ffi_com", "S_OK", 0),
    ("windows_ffi_com", "E_ACCESSDENIED", 0x80070005 - _SIGNED),
    ("windows_ffi_com", "UIA_E_ELEMENTNOTENABLED", 0x80040200 - _SIGNED),
    ("windows_ffi_com", "UIA_E_TIMEOUT", 0x80131505 - _SIGNED),
    ("windows_ffi_com", "RPC_E_CHANGED_MODE", 0x80010106),
    ("windows_ffi_com", "COINIT_MULTITHREADED", 0),
    ("windows_ffi_com", "CLSCTX_INPROC_SERVER", 1),
    ("windows_ffi_com", "VT_EMPTY", 0),
    ("windows_ffi_com", "VT_NULL", 1),
    ("windows_ffi_com", "VT_I2", 2),
    ("windows_ffi_com", "VT_I4", 3),
    ("windows_ffi_com", "VT_R8", 5),
    ("windows_ffi_com", "VT_BSTR", 8),
    ("windows_ffi_com", "VT_BOOL", 11),
    ("windows_ffi_com", "VT_UNKNOWN", 13),
    ("windows_ffi_com", "VT_I8", 20),
    ("windows_ffi_com", "VT_ARRAY", 0x2000),
    ("windows_ffi_com", "VT_ARRAY_R8", 0x2005),
    ("windows_ffi_com", "VT_ARRAY_I4", 0x2003),
    ("windows_ffi_com", "UIA_ScrollPatternNoScroll", -1.0),
    ("windows_ffi_com", "DPI_AWARENESS_CONTEXT_UNAWARE", -1),
    ("windows_ffi_com", "DPI_AWARENESS_CONTEXT_SYSTEM_AWARE", -2),
    ("windows_ffi_com", "DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE", -3),
    ("windows_ffi_com", "DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2", -4),
    ("windows_ffi_com", "GA_ROOT", 2),
    ("windows_ffi_com", "GA_ROOTOWNER", 3),
    ("windows_ffi_com", "GWL_STYLE", -16),
    ("windows_ffi_com", "WS_DISABLED", 0x08000000),
    ("windows_ffi_com", "PROCESS_QUERY_LIMITED_INFORMATION", 0x1000),
    ("windows_ffi_com", "CLSID_CUIAutomation8_STR", "{e22ad333-b25f-460c-83d0-0581107395c9}"),
    ("windows_ffi_com", "IID_IUIAutomation2_STR", "{34723aff-0c9d-49d0-9896-7ab52df8cd8a}"),
    ("windows_ffi_com", "CLSID_CUIAutomation_STR", "{ff48dba4-60ef-4201-aa87-54103eef594e}"),
    ("windows_ffi_com", "IID_IUIAutomation_STR", "{30cbe57d-d9d0-452a-ab13-7ac5ac4825ee}"),
    # The client's two timeouts are this package's own choice, pinned here so a change
    # to either is a reviewed one.
    ("windows_ffi_com", "UIA_CONNECTION_TIMEOUT_MS", 2000),
    ("windows_ffi_com", "UIA_TRANSACTION_TIMEOUT_MS", 5000),
    ("windows_ffi_window", "MONITOR_DEFAULTTONEAREST", 2),
    ("windows_ffi_window", "MDT_EFFECTIVE_DPI", 0),
    ("windows_ffi_window", "DWMWA_CLOAKED", 14),
    ("windows_ffi_window", "GWL_EXSTYLE", -20),
    ("windows_ffi_window", "GW_HWNDNEXT", 2),
    ("windows_ffi_window", "GW_OWNER", 4),
    ("windows_ffi_window", "WS_EX_LAYERED", 0x00080000),
    ("windows_ffi_window", "ERROR_INSUFFICIENT_BUFFER", 122),
    ("windows_ffi_window", "WM_NULL", 0x0000),
    ("windows_ffi_window", "SMTO_BLOCK", 0x0001),
    ("windows_ffi_window", "SMTO_ABORTIFHUNG", 0x0002),
    ("windows_ffi_window", "ERROR_TIMEOUT", 1460),
    # The probe's bound is the client's connection timeout, pinned for the same reason.
    ("windows_ffi_window", "RESPONSE_PROBE_MS", 2000),
    # The retry size is the longest path Windows allows, 32,767 characters and the
    # terminator. The first read's size is this package's own choice, pinned here so a
    # change to it is a reviewed one.
    ("windows_ffi_window", "IMAGE_PATH_MAX_CHARS", 32768),
    ("windows_ffi_window", "IMAGE_PATH_CHARS", 1024),
    # The agent cursor's own window, drawn by the Windows overlay child.
    ("overlay_win_proc", "WS_POPUP", 0x80000000),
    ("overlay_win_proc", "WS_EX_TRANSPARENT", 0x00000020),
    ("overlay_win_proc", "WS_EX_TOPMOST", 0x00000008),
    ("overlay_win_proc", "WS_EX_TOOLWINDOW", 0x00000080),
    ("overlay_win_proc", "WS_EX_LAYERED", 0x00080000),
    ("overlay_win_proc", "WS_EX_NOACTIVATE", 0x08000000),
    ("overlay_win_proc", "GWL_EXSTYLE", -20),
    ("overlay_win_proc", "GW_HWNDPREV", 3),
    ("overlay_win_proc", "HWND_TOP", 0),
    ("overlay_win_proc", "SWP_NOSIZE", 0x0001),
    ("overlay_win_proc", "SWP_NOZORDER", 0x0004),
    ("overlay_win_proc", "SWP_NOACTIVATE", 0x0010),
    ("overlay_win_proc", "SWP_SHOWWINDOW", 0x0040),
    ("overlay_win_proc", "SWP_NOOWNERZORDER", 0x0200),
    ("overlay_win_proc", "SW_HIDE", 0),
    ("overlay_win_proc", "ULW_ALPHA", 0x00000002),
    ("overlay_win_proc", "AC_SRC_OVER", 0),
    ("overlay_win_proc", "AC_SRC_ALPHA", 1),
    ("overlay_win_proc", "WDA_EXCLUDEFROMCAPTURE", 0x00000011),
    ("overlay_win_proc", "DWMWA_CLOAKED", 14),
    ("overlay_win_proc", "S_OK", 0),
    ("overlay_win_proc", "PM_REMOVE", 0x0001),
    ("overlay_win_proc", "QS_ALLINPUT", 0x04FF),
    ("overlay_win_proc", "BI_RGB", 0),
    ("overlay_win_proc", "DIB_RGB_COLORS", 0),
    ("overlay_win_proc", "ERROR_CLASS_ALREADY_EXISTS", 1410),
    ("overlay_win_proc", "DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2", -4),
    ("overlay_win_proc", "USER_DEFAULT_SCREEN_DPI", 96),
    ("overlay_win_proc", "SM_XVIRTUALSCREEN", 76),
    ("overlay_win_proc", "SM_YVIRTUALSCREEN", 77),
    ("overlay_win_proc", "SM_CXVIRTUALSCREEN", 78),
    ("overlay_win_proc", "SM_CYVIRTUALSCREEN", 79),
    ("windows_ffi", "INPUT_MOUSE", 0),
    ("windows_ffi", "INPUT_KEYBOARD", 1),
    ("windows_ffi", "KEYEVENTF_EXTENDEDKEY", 0x0001),
    ("windows_ffi", "KEYEVENTF_KEYUP", 0x0002),
    ("windows_ffi", "KEYEVENTF_UNICODE", 0x0004),
    ("windows_ffi", "MOUSEEVENTF_MOVE", 0x0001),
    ("windows_ffi", "MOUSEEVENTF_LEFTDOWN", 0x0002),
    ("windows_ffi", "MOUSEEVENTF_LEFTUP", 0x0004),
    ("windows_ffi", "MOUSEEVENTF_RIGHTDOWN", 0x0008),
    ("windows_ffi", "MOUSEEVENTF_RIGHTUP", 0x0010),
    ("windows_ffi", "MOUSEEVENTF_MIDDLEDOWN", 0x0020),
    ("windows_ffi", "MOUSEEVENTF_MIDDLEUP", 0x0040),
    ("windows_ffi", "MOUSEEVENTF_VIRTUALDESK", 0x4000),
    ("windows_ffi", "MOUSEEVENTF_ABSOLUTE", 0x8000),
    ("windows_ffi", "_ABSOLUTE_RANGE", 65535),
    ("windows_ffi", "SM_XVIRTUALSCREEN", 76),
    ("windows_ffi", "SM_YVIRTUALSCREEN", 77),
    ("windows_ffi", "SM_CXVIRTUALSCREEN", 78),
    ("windows_ffi", "SM_CYVIRTUALSCREEN", 79),
    ("capture_windows", "PW_RENDERFULLCONTENT", 0x00000002),
    ("capture_windows", "_BI_RGB", 0),
    ("capture_windows", "_DIB_RGB_COLORS", 0),
    ("capture_windows", "_GDIP_OK", 0),
    ("capture_windows", "_ENCODER_PARAMETER_VALUE_TYPE_LONG", 4),
    ("capture_windows", "_INTERPOLATION_HIGH_QUALITY_BICUBIC", 7),
    ("capture_windows", "_PIXEL_OFFSET_HALF", 4),
    # ``PixelFormat24bppRGB`` is ``8 | (24 << 8) | PixelFormatGDI``, 137224.
    ("capture_windows", "_PIXELFORMAT_24BPP_RGB", 0x00021808),
    ("capture_windows", "_ENCODER_QUALITY_GUID", "{1D5BE4B5-FA4A-452D-9CDD-5DB35105E7EB}"),
    ("launch_windows", "_TOKEN_QUERY", 0x0008),
    ("launch_windows", "_TOKEN_USER_CLASS", 1),
    ("launch_windows", "_SE_FILE_OBJECT", 1),
    ("launch_windows", "_OWNER_SECURITY_INFORMATION", 0x00000001),
    ("windows_desktop", "_ERROR_ACCESS_DENIED", 5),
    ("windows_desktop", "_DESKTOP_READOBJECTS", 0x0001),
    ("windows_desktop", "_UOI_NAME", 2),
]

#: Virtual-Key Codes (``winuser.h``) for every named key the table maps. Letters and
#: digits are their uppercase ASCII codes, ``VK_F1`` is 0x70 and ``VK_NUMPAD0`` 0x60.
_VK_NAMED = {
    "backspace": 0x08,  # VK_BACK
    "tab": 0x09,  # VK_TAB
    "keypadclear": 0x0C,  # VK_CLEAR
    "return": 0x0D,  # VK_RETURN
    "keypadenter": 0x0D,  # VK_RETURN, sent with the extended flag
    "escape": 0x1B,  # VK_ESCAPE
    "space": 0x20,  # VK_SPACE
    "spacebar": 0x20,
    " ": 0x20,
    "pageup": 0x21,  # VK_PRIOR
    "pagedown": 0x22,  # VK_NEXT
    "end": 0x23,  # VK_END
    "home": 0x24,  # VK_HOME
    "arrowleft": 0x25,  # VK_LEFT
    "arrowup": 0x26,  # VK_UP
    "arrowright": 0x27,  # VK_RIGHT
    "arrowdown": 0x28,  # VK_DOWN
    "insert": 0x2D,  # VK_INSERT
    "delete": 0x2E,  # VK_DELETE
    "forwarddelete": 0x2E,
    "help": 0x2F,  # VK_HELP
    "keypadmultiply": 0x6A,  # VK_MULTIPLY
    "keypadplus": 0x6B,  # VK_ADD
    "keypadminus": 0x6D,  # VK_SUBTRACT
    "keypaddecimal": 0x6E,  # VK_DECIMAL
    "keypaddivide": 0x6F,  # VK_DIVIDE
    "mute": 0xAD,  # VK_VOLUME_MUTE
    "volumedown": 0xAE,  # VK_VOLUME_DOWN
    "volumeup": 0xAF,  # VK_VOLUME_UP
    "semicolon": 0xBA,  # VK_OEM_1
    "equals": 0xBB,  # VK_OEM_PLUS
    "keypadequals": 0xBB,
    "comma": 0xBC,  # VK_OEM_COMMA
    "minus": 0xBD,  # VK_OEM_MINUS
    "period": 0xBE,  # VK_OEM_PERIOD
    "slash": 0xBF,  # VK_OEM_2
    "backtick": 0xC0,  # VK_OEM_3
    "leftbracket": 0xDB,  # VK_OEM_4
    "backslash": 0xDC,  # VK_OEM_5
    "rightbracket": 0xDD,  # VK_OEM_6
    "apostrophe": 0xDE,  # VK_OEM_7
}


def test_every_uia_enum_value_is_the_type_library_value() -> None:
    """Each ``ScrollAmount``, ``ExpandCollapseState``, ``TreeScope``,
    ``AutomationElementMode`` and ``ToggleState`` member and each pattern id the bindings
    define, against the type library. Equality, so a constant added without a row fails.
    """
    defined = {
        name: value
        for name, value in vars(windows_ffi_com).items()
        if name.startswith(_ENUM_PREFIXES)
        or (name.startswith("UIA_") and name.endswith("PatternId"))
    }
    assert defined == _TYPE_LIBRARY_VALUES


def test_each_scroll_direction_sends_a_page_in_the_sdk_numbers() -> None:
    """The direction table spelled in the type library's numbers: ``LargeDecrement`` 0
    toward the top or left, ``LargeIncrement`` 3 toward the bottom or right, and
    ``NoAmount`` 2 on the idle axis. 4 there would be ``SmallIncrement``, a line."""
    assert windows_driver._SCROLL_AXES == {
        "up": (2, 0),
        "down": (2, 3),
        "left": (0, 2),
        "right": (3, 2),
    }


def test_every_control_type_role_is_the_type_library_name() -> None:
    """A role is the control type's own name: ``UIA_<Role>ControlTypeId``."""
    expected = {
        control_type: name.removeprefix("UIA_").removesuffix("ControlTypeId")
        for name, control_type in _TYPE_LIBRARY_CONTROL_TYPES.items()
    }
    assert snapshot_windows.CONTROL_TYPE_ROLES == expected


@pytest.mark.parametrize(
    ("module", "name", "value"), _DOCUMENTED, ids=[f"{m}.{n}" for m, n, _ in _DOCUMENTED]
)
def test_every_win32_constant_is_the_documented_value(module: str, name: str, value) -> None:
    owner = importlib.import_module(f"kiro_crew.computer_use.{module}")
    assert getattr(owner, name) == value


def test_every_public_binding_constant_has_a_row() -> None:
    """A public numeric constant added to a binding owner fails until it is pinned here.

    Property and pattern ids are left to their own pins, and the underscored names
    elsewhere are this list's rows or tuning values of the package's own.
    """
    pinned = {name for _module, name, _value in _DOCUMENTED}
    for module in ("windows_ffi", "windows_ffi_com", "windows_ffi_window"):
        owner = importlib.import_module(f"kiro_crew.computer_use.{module}")
        spelled = {
            name
            for name, value in vars(owner).items()
            if name.isupper()
            and not name.startswith("_")
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
            and not name.endswith(("PropertyId", "PatternId"))
        }
        assert spelled - pinned == set(), module


def test_every_virtual_key_code_is_the_winuser_value() -> None:
    expected = {
        **{c: ord(c.upper()) for c in string.ascii_lowercase},
        **{d: ord(d) for d in string.digits},
        **{f"keypad{n}": 0x60 + n for n in range(10)},
        **{f"f{n}": 0x70 + n - 1 for n in range(1, 21)},
        **_VK_NAMED,
    }
    assert windows_ffi.VK_CODES == expected
    assert windows_ffi.VK_MODIFIERS == {
        "shift": 0x10,  # VK_SHIFT
        "ctrl": 0x11,  # VK_CONTROL
        "alt": 0x12,  # VK_MENU
        "win": 0x5B,  # VK_LWIN
    }
