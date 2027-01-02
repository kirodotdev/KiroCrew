"""The Windows native layer: its import path, and its ``SendInput`` keyboard and mouse input.

Everything native for Windows lives here: the UI Automation COM client, its
vtable dispatch and the library loader in :mod:`~kiro_crew.computer_use.windows_ffi_com`;
VARIANT/BSTR marshalling, element reads and actions and the bounded walk in
:mod:`~kiro_crew.computer_use.windows_ffi_uia`; window enumeration and the DPI awareness
scope in :mod:`~kiro_crew.computer_use.windows_ffi_window`; and the keyboard and mouse
input below, with the reads of whether a window takes input. Every other Windows
computer-use module talks to the OS through these helpers, read and patched as
``windows_ffi.<name>`` (see :mod:`kiro_crew._facade_mirror`), so the FFI hazards are
audited in one place, the same property ``macos_ffi`` holds for macOS.

``import ctypes`` is a top-level import statement, but **no ``WinDLL`` runs at
module scope**. The libraries load inside :func:`_libraries`, cached in a module
global, and raise :class:`ComputerUseUnsupported` off Windows — so this family
imports cleanly on the macOS and Linux CI shards, and a test can exercise the
binding logic with a fake loader. ``from ctypes import wintypes`` supplies type
ALIASES only and imports cleanly on POSIX, which is what lets the structures
sit at module scope on every platform.

UI Automation is COM-only — there is no C API — so every call is a manual vtable
dispatch. That makes the hazards here different in kind from the macOS ones:
**the slot index IS the ABI**, and a wrong index is an access violation that
kills the interpreter with no Python traceback, taking the gateway (and with it
cron, Slack and every session) down. Six hazards this family exists to contain,
each measured on Windows 11:

1. **A wrong vtable slot is a process abort, not an exception.** A blind slot
   sweep produced a real ``EXIT=139``. Hence :data:`_VTABLE`: every slot index in
   this package appears exactly once, in that table, and :func:`vcall` resolves by METHOD
   NAME so no call site can hand-roll an index.
2. **Two slots return ``S_OK`` while doing the WRONG thing.**
   ``ElementFromHandle`` is slot 6; slot 7 is ``ElementFromPoint``, and handed an
   HWND it reads it as a screen coordinate and cheerfully resolves to the whole
   DESKTOP. A desktop-scoped walk then reads every application's tree while
   looking like it worked, so :func:`element_from_hwnd` treats a NULL result as a
   hard error and never falls through.
3. **A missing ``argtypes`` truncates a 64-bit pointer to 32 bits.** An HWND
   passed as a bare Python int is the common form of this; every handle crosses
   the boundary as ``c_void_p``. :data:`_FN_SPECS` carries both ``argtypes`` and
   ``restype`` on every row and :func:`_bind` RAISES on ``argtypes=None`` rather
   than accepting the ctypes default.
4. **A BSTR must be decoded BEFORE ``VariantClear``.** Afterwards the freed block
   is reused, and different properties read back byte-identical — which looks
   exactly like a wrong-property bug and is not. :func:`variant_value` copies out
   first, with ``SysStringLen`` rather than a NUL scan so an embedded NUL cannot
   truncate a value.
5. **``restype`` must be ``c_long``, never ``ctypes.HRESULT``.** ``HRESULT``
   raises on a failure code, which turns an EXPECTED ``E_INVALIDARG`` — the
   normal answer for an unsupported property id — into an exception that reads
   like a crash.
6. **A ``ctypes.Structure`` declared in a function body leaks forever.**
   ``ctypes.POINTER`` memoises the type in a module-level dict with no eviction,
   so every call pins a fresh pair of type objects. Every structure and union
   in this family is at module scope.

**The secure-field decision is the security-critical function in this family.**
:func:`is_secure_element` gates three separate floors — value redaction, input
refusal and whole-window screenshot suppression — so it fails CLOSED. See its
docstring for the decision table and for why a cached value may never decide it.
"""

from __future__ import annotations

import ctypes
import importlib as _importlib
import math
import sys as _sys

# ``ManualClock.install(monkeypatch, windows_ffi)`` finds the clock in this module's own
# namespace; the mirror carries the patch to ``windows_ffi_uia``, whose walk reads it.
import time  # noqa: F401
from ctypes import wintypes  # type aliases only; imports cleanly on every platform
from typing import TYPE_CHECKING, Sequence

from kiro_crew import platform_compat  # noqa: F401
from kiro_crew import _facade_mirror
from kiro_crew.computer_use import backend, served_call, types, windows_desktop
from kiro_crew.computer_use.types import (
    ERR_CLICKS_SENT,
    ERR_PARTLY_SENT,
    ComputerUseError,
    ComputerUseUnsupported,
    PartialPointerGesture,
)
from kiro_crew.computer_use.windows_ffi_com import (
    GA_ROOT,
    GA_ROOTOWNER,
    GWL_STYLE,
    WS_DISABLED,
    _libraries,
    release,
)
from kiro_crew.computer_use.windows_ffi_window import quantize_point

# ── Keyboard: SendInput ──
#
# **This is the one input path on Windows that is not confined to the target
# application.** ``SendInput`` takes no hwnd and no pid: it injects at the session
# level and delivery follows whatever holds focus, so unlike macOS's
# ``CGEventPostToPid`` there is no per-process keystroke route at all. Two
# consequences the callers must honour, both enforced in ``windows_driver``:
#
# * the target must be FOCUSED first (``set_element_focus``) and the result must
#   report the focus take (``DriverResult.took_focus``), because the operator's
#   caret really did move;
# * a keystroke is never a fallback for a failed focus. If focus did not land where
#   the model aimed, the keystrokes would go to whatever the application had
#   focused — which can be the password field the secure check just refused.
#
# Each send asks ``served_call.check`` right before its keys: a person can press Stop while
# the focus is read, which the callers do last. That question waits for nothing on Windows
# (only the desktop agent's can, and that is macOS only), so the focus read still holds.


def _vk_table() -> "dict[str, int]":
    """Canonical key name -> Windows virtual-key code.

    Keyed on :data:`keymap.KEY_ALIASES`' canonical names, which is what makes this
    table small enough to audit: every alias the model may spell (``esc``,
    ``pgdn``, ``arrowleft``) resolves to one entry here.

    Built by a function rather than written out so the 26 letters, 10 digits and 20
    function keys are generated instead of transcribed — three ranges where a typo
    is invisible on review and sends a neighbouring key at runtime.

    ``test_computer_use_windows_input.py`` asserts this table covers every canonical
    name ``keymap`` can produce, so a key added there cannot ship unmapped.
    """
    letters = {chr(c): c - 32 for c in range(ord("a"), ord("z") + 1)}
    digits = {chr(c): c for c in range(ord("0"), ord("9") + 1)}
    named = {
        # Editing / whitespace. ``delete`` and ``backspace`` are DIFFERENT keys
        # here, which is why keymap refuses to fold them onto one canonical name.
        "backspace": 0x08,
        "tab": 0x09,
        "return": 0x0D,
        "escape": 0x1B,
        "space": 0x20,
        "spacebar": 0x20,
        " ": 0x20,
        "delete": 0x2E,  # VK_DELETE — forward delete
        "forwarddelete": 0x2E,
        "insert": 0x2D,
        "help": 0x2F,  # VK_HELP
        # Navigation
        "pageup": 0x21,
        "pagedown": 0x22,
        "end": 0x23,
        "home": 0x24,
        "arrowleft": 0x25,
        "arrowup": 0x26,
        "arrowright": 0x27,
        "arrowdown": 0x28,
        # Punctuation (OEM codes, US layout)
        "semicolon": 0xBA,
        "equals": 0xBB,
        "comma": 0xBC,
        "minus": 0xBD,
        "period": 0xBE,
        "slash": 0xBF,
        "backtick": 0xC0,
        "leftbracket": 0xDB,
        "backslash": 0xDC,
        "rightbracket": 0xDD,
        "apostrophe": 0xDE,
        # Keypad
        "keypadmultiply": 0x6A,
        "keypadplus": 0x6B,
        "keypadminus": 0x6D,
        "keypaddecimal": 0x6E,
        "keypaddivide": 0x6F,
        "keypadclear": 0x0C,  # VK_CLEAR
        "keypadenter": 0x0D,  # no distinct VK; Return with the extended flag
        "keypadequals": 0xBB,
        # Media
        "mute": 0xAD,
        "volumedown": 0xAE,
        "volumeup": 0xAF,
    }
    named.update({f"keypad{n}": 0x60 + n for n in range(10)})
    named.update({f"f{n}": 0x70 + (n - 1) for n in range(1, 21)})
    return {**letters, **digits, **named}


#: Canonical key name -> VK code. See :func:`_vk_table`.
VK_CODES: "dict[str, int]" = _vk_table()

#: Canonical modifier name -> VK code. Two names in the platform-free vocabulary are
#: deliberately ABSENT, and a spec naming either is refused rather than silently
#: dropped — dropping a modifier sends a DIFFERENT chord than the caller asked for.
#:
#: * ``fn`` has no virtual-key code at all; it is handled in keyboard firmware below
#:   the OS.
#: * ``capslock`` is a LOCK on Windows, not a holdable modifier. macOS models it as
#:   ``FLAG_ALPHA_SHIFT``, a per-event flag that applies to the one synthesized event
#:   and changes no machine state — but ``VK_CAPITAL`` down/up TOGGLES the lock, and
#:   the flip persists after the chord, so ``capslock+a`` would leave every subsequent
#:   keystroke the OPERATOR types capitalized. That is exactly the kind of residual
#:   state this driver must not leave behind, and unlike the other modifiers it cannot
#:   be undone by releasing the key. Refusing is the honest answer: a caller who wants
#:   a capital letter should send ``shift+a`` or the character itself.
VK_MODIFIERS: "dict[str, int]" = {
    "shift": 0x10,
    "ctrl": 0x11,
    "alt": 0x12,
    "win": 0x5B,  # VK_LWIN
}

#: Modifiers absent from :data:`VK_MODIFIERS` for a REASON rather than an omission,
#: each with the refusal that says which. A caller told only "no virtual-key code"
#: would reasonably read it as a gap to work around; these are decisions, and the
#: message names the working alternative so the model spends no turn guessing.
_UNHOLDABLE_MODIFIERS: "dict[str, str]" = {
    "capslock": (
        "'capslock' cannot be used as a modifier on Windows: VK_CAPITAL TOGGLES a "
        "machine-wide lock rather than being held, so the flip would persist after "
        "this call and capitalize everything the operator types next. Send 'shift+<key>' "
        "for one capital, or type the character directly with computer_type_text"
    ),
    "fn": (
        "'fn' has no virtual-key code on Windows: it is handled in keyboard firmware "
        "below the OS, so no synthesized event can carry it. Name the key the "
        "combination produces instead (for example 'f5' or 'home')"
    ),
}

#: Keys that MUST carry ``KEYEVENTF_EXTENDEDKEY``. Without it the injected scan
#: code is the numpad twin of the same VK, so an arrow key moves the caret only
#: while NumLock happens to be off and Insert/Delete hit the keypad instead.
_EXTENDED_KEYS: frozenset[str] = frozenset(
    {
        "arrowleft",
        "arrowright",
        "arrowup",
        "arrowdown",
        "home",
        "end",
        "pageup",
        "pagedown",
        "insert",
        "delete",
        "forwarddelete",
        "keypadenter",
        "keypaddivide",
        "mute",
        "volumeup",
        "volumedown",
    }
)

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_EXTENDEDKEY = 0x0001


class KEYBDINPUT(ctypes.Structure):
    """Module scope: a Structure in a function body leaks (hazard 6)."""

    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class MOUSEINPUT(ctypes.Structure):
    """Module scope: a Structure in a function body leaks (hazard 6)."""

    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _INPUTUNION(ctypes.Union):
    # BOTH arms are declared, and the size is what matters: ``SendInput`` is passed
    # ``sizeof(INPUT)`` as ``cbSize`` and rejects the whole call with
    # ERROR_INVALID_PARAMETER if it disagrees. A union missing the larger arm would
    # under-report that size and every call would silently fail.
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


def _key_event(vk: int, scan: int, flags: int) -> INPUT:
    """One INPUT record. ``dwExtraInfo`` stays NULL, which is what we inject with."""
    record = INPUT()
    record.type = INPUT_KEYBOARD
    record.u.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=None)
    return record


def _send(records: "Sequence[INPUT]") -> "tuple[int, int]":
    """Submit records in ONE ``SendInput`` call. Returns ``(accepted, error)``.

    One call rather than a loop per key, and that is required rather than an
    optimization: ``SendInput`` guarantees the batch is not interleaved with other
    threads' input, so a chord cannot have a foreign keystroke land between its
    modifier-down and key-down. A loop offers no such guarantee.

    *accepted* is how many records ``SendInput`` inserted, a prefix of *records*. A
    short count means Windows refused the rest: a low-level hook that swallows an
    injected event still lets ``SendInput`` count it. *error* is ``GetLastError`` after
    a short count and 0 after a full one; the last error is cleared before the call, so
    it is this call's own. Measured in a locked or disconnected session: 0 inserted,
    error 5.
    """
    if not records:
        return 0, 0
    libs = _libraries()
    count = len(records)
    array = (INPUT * count)(*records)
    ctypes.set_last_error(0)  # type: ignore[attr-defined]
    accepted = int(libs["user32"].SendInput(count, array, ctypes.sizeof(INPUT)))
    if accepted >= count:
        return accepted, 0
    return accepted, int(ctypes.get_last_error())  # type: ignore[attr-defined]


#: A gesture whose FIRST batch Windows accepted none of. ``SendInput`` inserts a prefix,
#: so nothing at all went out: no release follows, because an up for a press that never
#: went out would release the operator's own physical hold of that key or button. The
#: cause is read after the refusal (``windows_desktop.refused_input_reason``).
_ERR_NOTHING_SENT = (
    "nothing was sent: Windows accepted none of the {gesture}'s input (SendInput "
    "inserted 0 of {count} records, error {error}), so the pointer did not move and no "
    "key or button is held. {reason}"
)


def _nothing_sent(gesture: str, count: int, error: int) -> str:
    """The refusal for a *gesture* whose first batch of *count* records inserted none."""
    return _ERR_NOTHING_SENT.format(
        gesture=gesture,
        count=count,
        error=error,
        reason=windows_desktop.refused_input_reason(),
    )


#: How many times a RELEASE batch is retried before giving up. A release is not
#: optional (see :func:`_send_release`), so it is worth retrying, but not forever: an
#: unbounded loop against a ``SendInput`` that keeps refusing would spin a pooled worker.
_RELEASE_ATTEMPTS = 3

#: A release still rejected after every attempt. ``SendInput`` reaches the whole
#: desktop, so this is worded as macOS words a ``global`` release it could not post:
#: the model reads one refusal and the user takes one step on either platform. Only a
#: control whose press went out is named, and ``{acted}`` says the gesture may have
#: landed only when its action record (a button-down, the chord's key-down) went out.
_ERR_RELEASE_REJECTED = (
    "{held} may still be held: {its} release could not be posted (Windows rejected it "
    "{attempts} times, error {error}).{acted} Press and release {it} to clear {it}."
)
_ACTED = " The {gesture} may have landed."
_NOT_ACTED = " The {gesture} itself was not sent."


def _listed(names: "Sequence[str]") -> str:
    """``a``, ``a and b`` or ``a, b and c``."""
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _release_rejected(controls: "Sequence[str]", gesture: str, *, acted: bool, error: int) -> str:
    """The refusal for a release whose *controls* stayed unreleased during *gesture*.

    *controls* holds one name per unreleased record, ``""`` for a record that holds
    nothing (the move that aims a drag's release). A list with no name falls back to
    the generic control rather than raising, because this runs where a press went out
    and the refusal is the only thing that can say so. *error* is the last attempt's.
    """
    named = [f"the {name}" for name in dict.fromkeys(name for name in controls if name)]
    if not named:
        named = ["a key or mouse button"]
    one = len(named) == 1
    return _ERR_RELEASE_REJECTED.format(
        held=_listed(named),
        its="its" if one else "their",
        it="it" if one else "them",
        attempts=_RELEASE_ATTEMPTS,
        error=error,
        acted=(_ACTED if acted else _NOT_ACTED).format(gesture=gesture),
    )


def _send_release(
    records: "Sequence[INPUT]",
    *,
    controls: "Sequence[str]",
    gesture: str,
    acted: bool = True,
    atomic: bool = False,
) -> None:
    """Submit RELEASE records, retrying, and raise if any stays unreleased.

    **A release is the one batch whose acceptance cannot be assumed.** ``SendInput``
    returns how many records it accepted and can stop early, and it returns NORMALLY,
    so a discarded count means a modifier or mouse button is left HELD on the operator's
    own machine. Nothing later un-holds it: a stuck Ctrl alters every keystroke they
    type next, and a stuck mouse button turns every motion of their hand into a drag,
    which on a file manager moves their files. Callers release only what went out: an
    up for a press that never went out would release the operator's own physical hold.

    So the count is checked and the unaccepted records are resubmitted. ``SendInput``
    accepts a prefix, so by default the retry is exactly ``records[accepted:]``; resending
    the whole batch would re-release keys already up, which is harmless but muddies what
    failed. Retrying is worth it here precisely because the alternative is not "the
    action failed" but "the operator's hardware is now wrong".

    **``atomic=True`` resends the WHOLE batch instead**, and a drag's release requires it.
    That batch is ``[move(point), button_up]``: the records are not independent, because
    the move is what AIMS the release. A tail-only retry after a partial acceptance resends
    the bare ``button_up``, which carries no coordinate and therefore releases wherever the
    cursor happens to be by then, so the drop lands somewhere the drag never travelled.
    Re-sending the move first is idempotent (a cursor position is state, not an edge), so
    the only cost is one redundant record.

    Raises :class:`ComputerUseUnsupported` when a record is still unreleased after
    :data:`_RELEASE_ATTEMPTS`. The caller must NOT swallow that: reporting success
    over a stuck modifier is what turns a failed keystroke into corrupted input.

    *controls* names the control each record releases, in the same order (``""`` for
    a record that releases nothing), and *gesture* names the gesture the release
    ends. The refusal names only the controls still unreleased, because those are
    the ones the operator has to press and release. *acted* says whether the gesture's
    action record went out: then the refusal says the gesture may have landed, so the
    model checks before repeating it, and otherwise that the gesture itself was not sent.
    """
    batch = list(records)
    pending = batch
    error = 0
    for _ in range(_RELEASE_ATTEMPTS):
        if not pending:
            return
        accepted, error = _send(pending)
        pending = batch if (atomic and accepted < len(pending)) else pending[accepted:]
    if pending:
        # ``pending`` is always a suffix of ``batch``, so its controls are the last ones.
        unreleased = list(controls)[len(batch) - len(pending) :]
        raise ComputerUseUnsupported(
            _release_rejected(unreleased, gesture, acted=acted, error=error)
        )


#: A chord whose key-down batch went out only in part: ``SendInput`` inserts a prefix
#: and the key comes last, so some modifiers went down and the key did not.
_ERR_CHORD_SHORT = (
    "the key press was only partly delivered (Windows accepted {accepted} of {total} "
    "key-down records, error {error}): {pressed} went down and {was} released again, and "
    "key {key!r} itself was not pressed"
)


def send_key_chord(key: str, modifiers: "Sequence[str]") -> None:
    """Press *key* with *modifiers* held, then release everything that went down.

    Verified against an instrumented WinForms window that logs every ``KeyDown`` it
    receives: ``a`` arrived as ``key=A``, ``cmd+a`` as ``key=A ctrl=True`` (the
    intent mapping, see ``keymap.MODIFIER_ALIASES``), ``backspace`` as ``key=Back``,
    and ``shift+home`` moved the selection to 0..10 read back through ``EM_GETSEL``.

    One measured non-result worth recording, so it is not mistaken for a bug here: a
    WinForms ``TextBox`` does NOT implement Ctrl+A. The chord arrives (the probe logs
    it) and the selection stays empty, because select-all is not a default binding on
    that control. Whether a chord DOES anything is the target's decision; this function
    is responsible only for delivering the one that was asked for.

    **Releases exactly the keys that went down, in REVERSE order.** A modifier left down
    is a stuck Ctrl/Alt on the operator's real keyboard, which affects every subsequent
    keystroke they type themselves, so every key whose press went out is released and
    the release is verified. A key whose press did not go out is not released: its up
    would release the operator's own physical hold of it. ``SendInput`` inserts a
    prefix, so the count says which went out:

    * all of them: the whole chord is released, and a rejected release may have
      followed a key press that landed;
    * none: nothing is released, and the refusal says nothing was sent and why;
    * some: only those modifiers are released, and the refusal says the key itself was
      not pressed, never that the key press may have landed.

    A raise from the press leaves the count unknown, so every key is released as if it
    went down.

    Raises :class:`ComputerUseUnsupported` for a key or modifier with no VK code
    rather than dropping it: a silently dropped modifier sends a DIFFERENT chord,
    and the whole point of routing through ``keymap.parse_spec`` upstream is that a
    keystroke the caller did not ask for never reaches a live window.
    """
    vk = VK_CODES.get(key)
    if vk is None:
        raise ComputerUseUnsupported(f"no Windows virtual-key code for {key!r}")
    mod_vks: list[int] = []
    for name in modifiers:
        mod_vk = VK_MODIFIERS.get(name)
        if mod_vk is None:
            if name in _UNHOLDABLE_MODIFIERS:
                raise ComputerUseUnsupported(_UNHOLDABLE_MODIFIERS[name])
            raise ComputerUseUnsupported(f"the {name!r} modifier has no Windows virtual-key code")
        mod_vks.append(mod_vk)

    flags = KEYEVENTF_EXTENDEDKEY if key in _EXTENDED_KEYS else 0
    down = [_key_event(m, 0, 0) for m in mod_vks] + [_key_event(vk, 0, flags)]
    up = [_key_event(vk, 0, flags | KEYEVENTF_KEYUP)] + [
        _key_event(m, 0, KEYEVENTF_KEYUP) for m in reversed(mod_vks)
    ]
    held = [f"key {key!r}"] + [f"{name} key" for name in reversed(modifiers)]
    served_call.check()
    try:
        accepted, error = _send(down)
    except Exception:
        _send_release(up, controls=held, gesture="key press")
        raise
    if accepted == 0:
        raise ComputerUseUnsupported(_nothing_sent("key press", len(down), error))
    if accepted >= len(down):
        # Verified, not merely submitted: the release batch can itself be truncated,
        # and ``_send_release`` retries the unaccepted tail and raises rather than
        # letting a held modifier pass silently.
        _send_release(up, controls=held, gesture="key press")
        return
    # The first ``accepted`` modifiers went down and the key did not. ``up`` and ``held``
    # list the modifiers last and reversed, so their last ``accepted`` entries are
    # exactly those modifiers' releases, in reverse order.
    _send_release(up[-accepted:], controls=held[-accepted:], gesture="key press", acted=False)
    pressed = [f"the {name} key" for name in modifiers[:accepted]]
    raise ComputerUseUnsupported(
        _ERR_CHORD_SHORT.format(
            accepted=accepted,
            total=len(down),
            error=error,
            pressed=_listed(pressed),
            was="was" if accepted == 1 else "were",
            key=key,
        )
    )


#: Typing whose batch Windows accepted none of: no record went out, so nothing was typed
#: and no key is held. The cause is read after the refusal, as for a gesture.
_ERR_TEXT_NONE = (
    "none of the {total} characters were accepted by the system input queue, so nothing "
    "was typed and no key is held. {reason}"
)


def send_text(text: str) -> int:
    """Type *text* as UNICODE key events. Returns the characters accepted.

    ``KEYEVENTF_UNICODE`` rather than a per-character VK lookup, for the same
    reason macOS posts Unicode events: it is layout-INDEPENDENT and can emit
    characters no single US keystroke reaches. A VK table would type the wrong
    character on a non-US layout, silently.

    Surrogate pairs are submitted as two records, which is how a non-BMP character
    (an emoji) has to cross this API.

    **Nothing went out is decided on the RECORD count, here, as the click, drag and
    chord decide it**, and raises :class:`ComputerUseUnsupported` saying nothing was
    typed and why Windows refused it. A count of whole characters cannot decide it: a
    batch whose first key-down alone went out counts 0 characters, yet that key-down may
    still type its character (``TranslateMessage`` turns it into a ``WM_CHAR``), and so
    may the first half of a surrogate pair. That returns 0, a partial value.
    """
    if not text:
        return 0
    records: list[INPUT] = []
    for char in text:
        for code in _utf16_units(char):
            records.append(_key_event(0, code, KEYEVENTF_UNICODE))
            records.append(_key_event(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
    served_call.check()
    accepted = _send(records)[0]
    if accepted == 0:
        raise ComputerUseUnsupported(
            _ERR_TEXT_NONE.format(total=len(text), reason=windows_desktop.refused_input_reason())
        )
    if accepted == len(records):
        return len(text)
    # A SHORT accept, reported in CHARACTERS the caller would recognise. Dividing the
    # record count by two is wrong for any non-BMP character: an emoji is a surrogate
    # PAIR, so it costs two code units and four records. ``"<emoji>a"`` with only the
    # first four records accepted has dropped the ``a``, yet ``accepted // 2`` is 2 —
    # exactly ``len(text)`` — so the caller's ``sent < len(text)`` check passes and the
    # partial write is reported as complete.
    #
    # So walk the same records back and count only the characters whose units ALL
    # landed. A character half-written is not counted, and the caller's text says the
    # field may hold a partial value, which covers it.
    sent_chars = 0
    consumed = 0
    for char in text:
        needed = len(_utf16_units(char)) * 2
        if consumed + needed > accepted:
            break
        consumed += needed
        sent_chars += 1
    return sent_chars


def _utf16_units(char: str) -> "list[int]":
    """The UTF-16 code units of one character (two for a non-BMP codepoint)."""
    encoded = char.encode("utf-16-le")
    return [int.from_bytes(encoded[i : i + 2], "little") for i in range(0, len(encoded), 2)]


# ── Mouse: the REAL pointer ──
#
# **Every function below moves the operator's physical cursor.** There is no
# app-scoped mouse route on Windows — ``SendInput`` carries no hwnd — so unlike
# macOS, where ``app_post`` delivers to one pid without touching the pointer, a
# coordinate click here IS a pointer warp. That is why:
#
# * ``policy.resolve_click_method`` must never resolve ``auto`` onto ``global``, and
#   nothing here serves ``auto`` + coordinates: a left single or double click is
#   pressed by element on the control a UIA hit test finds on top at the point
#   (``point_hit_windows``), and any other is refused rather than routed to the only
#   method that could serve it;
# * the driver runs ``apps_windows.hwnd_owns_point`` before every call here. A
#   global event lands on whatever owns the pixel, so an authorized app's grant
#   does not authorize the coordinate.

INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

#: ``SendInput``'s absolute coordinates are normalized to 0..65535 across the
#: VIRTUAL desktop, NOT pixels — a pixel value passed here lands near the top-left
#: corner on any real screen.
_ABSOLUTE_RANGE = 65535

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79


#: Button name -> (down flag, up flag). Names match ``types.MOUSE_BUTTONS``.
_MOUSE_FLAGS: "dict[str, tuple[int, int]]" = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}


def _virtual_screen() -> "tuple[int, int, int, int]":
    """``(left, top, width, height)`` of the whole virtual desktop, in pixels.

    Read from ``GetSystemMetrics`` rather than assumed to start at (0, 0): a
    secondary monitor placed left of or above the primary gives the virtual desktop
    a NEGATIVE origin, and normalizing against a (0, 0) origin would land every
    click on the wrong monitor.

    **MUST be called inside :func:`dpi_awareness_scope`**, because these metrics are
    virtualized exactly like every other coordinate. Measured on a 125% display:
    ``(0, 0, 1536, 960)`` unaware against ``(0, 0, 1920, 1200)`` aware — so the same
    element rect normalizes to 32768 in one state and 26214 in the other, a 25%
    error that puts the click ~480px from the target. The caller cannot detect it
    afterwards: both answers look like valid coordinates.
    """
    libs = _libraries()
    get = libs["user32"].GetSystemMetrics
    return (
        int(get(SM_XVIRTUALSCREEN)),
        int(get(SM_YVIRTUALSCREEN)),
        int(get(SM_CXVIRTUALSCREEN)),
        int(get(SM_CYVIRTUALSCREEN)),
    )


def virtual_screen() -> "tuple[int, int, int, int]":
    """:func:`_virtual_screen`, for a caller outside this module; the same scope rule holds."""
    return _virtual_screen()


def _normalized(x: float, y: float) -> "tuple[int, int]":
    """Screen pixels -> ``SendInput``'s 0..65535 absolute space.

    Rounds to the nearest unit rather than truncating: on a 1920-wide desktop one
    normalized unit is ~0.03px, so truncation is harmless, but on a small virtual
    desktop it can shift the point a whole pixel — enough to miss a 1px border.
    """
    left, top, width, height = _virtual_screen()
    if width <= 0 or height <= 0:
        raise ComputerUseUnsupported("the virtual screen reported a zero extent")
    # ``ceil`` over ``extent - 1``, and BOTH halves were measured rather than derived:
    # the cursor was moved to real pixels and read back with ``GetCursorPos``, sweeping
    # 13 x values across a 1920-wide desktop.
    #
    #     round(x * 65535 / width)       10 of 13 wrong (every point 1px low)
    #     round(x * 65535 / (width-1))    3 of 13 wrong (small x still 1px low)
    #     ceil (x * 65535 / (width-1))    0 of 13 wrong
    #
    # The OS FLOORS when it maps the normalized value back, so ceiling is its inverse;
    # rounding lands short for any x whose quotient falls below the .5 boundary. Plain
    # arithmetic makes the round form look correct because it is exact at 0 and at the
    # centre — the two points a spot check picks.
    #
    # A 1px error is not cosmetic: it is the difference between the edge pixel of the
    # authorized window and the first pixel of whatever sits behind it, and
    # ``hwnd_owns_point`` validated the point we were ASKED for, not the one we send.
    #
    # A single-pixel extent has no span to divide by, so it degenerates to 0 — the only
    # coordinate such a screen has.
    span_x = width - 1
    span_y = height - 1
    # The SAME pixel the confinement check authorized — see ``quantize_point``.
    px, py = quantize_point(x, y)
    nx = 0 if span_x <= 0 else math.ceil((px - left) * _ABSOLUTE_RANGE / span_x)
    ny = 0 if span_y <= 0 else math.ceil((py - top) * _ABSOLUTE_RANGE / span_y)
    return max(0, min(_ABSOLUTE_RANGE, nx)), max(0, min(_ABSOLUTE_RANGE, ny))


def _mouse_event(flags: int, *, x: int = 0, y: int = 0, data: int = 0) -> INPUT:
    record = INPUT()
    record.type = INPUT_MOUSE
    record.u.mi = MOUSEINPUT(dx=x, dy=y, mouseData=data, dwFlags=flags, time=0, dwExtraInfo=None)
    return record


def _move_to(x: float, y: float) -> INPUT:
    """An absolute move record. ``VIRTUALDESK`` is required for a multi-monitor desktop."""
    nx, ny = _normalized(x, y)
    return _mouse_event(
        MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, x=nx, y=ny
    )


#: A click whose batch went out only in part, after its first press went out: that
#: press's up went out in the batch or was released after it, so no button is held.
_ERR_CLICK_PRESSED = (
    "the click was only partly delivered (Windows accepted {accepted} of {total} input "
    "records, error {error}): the {button} mouse button was pressed and released at the "
    "point, so the click may have landed"
)
#: A click whose batch went out up to its move only.
_ERR_CLICK_NOT_PRESSED = (
    "the click was only partly delivered (Windows accepted {accepted} of {total} input "
    "records, error {error}): the pointer moved to the point, but the {button} mouse "
    "button was not pressed, so nothing was clicked"
)
_CLICK_TOO_LATE = "the next click would have come too late to be part of a double click"


def _double_click_secs() -> float:
    """How far apart two presses may be to count as a double click, as the user set it."""
    return _libraries()["user32"].GetDoubleClickTime() / 1000


def post_mouse_click(x: float, y: float, *, button: str, count: int) -> None:
    """Move the REAL cursor to the point and click it *count* times.

    The move and the button events of a click go in ONE ``SendInput`` batch so no other
    thread's input can interleave between them; without that, a click can land at
    wherever the pointer was moved to next rather than where it was aimed. Each click is
    a batch of its own, since right before each press a call that has the question is asked
    whether it may still go to its point (``served_call.ServedCall.press``): the first of
    two can have brought another control or another app's window there. The app gets
    ``types.NEXT_CLICK_SETTLE_SECS`` for a click before that is asked for the next one. Windows
    tells a double click by the time and the distance between the presses, not by the
    batch, so a click that would come after the user's double-click time is not sent: it
    would be a click by itself.

    Raises for an unknown button rather than defaulting to left: substituting a
    button performs a different gesture (a left click activates where a right click
    would have opened a menu), which is the same reason ``keymap`` refuses an
    unknown modifier.

    **A SHORT batch is reported, and released only after a press that went out.**
    ``SendInput`` returns how many records it inserted, a prefix of the batch, and it
    returns NORMALLY, so nothing raises. A batch cut between a button-down and its
    button-up leaves the operator's real mouse button PHYSICALLY HELD, and nothing later
    un-holds it: every subsequent motion of their own hand becomes a drag, which on a
    file manager or a canvas moves or destroys their data. So the count is checked, the
    button is released when the last record that went out is a press, and the caller is
    told the click failed rather than being allowed to read silence as success. A count
    that ends on the move or on an up holds nothing, so no up is sent: an up for a press
    that never went out would release the operator's own hold of that button.

    * Nothing inserted at all raises :class:`ComputerUseUnsupported` saying nothing was
      sent, the pointer did not move and why Windows refused it.
    * Anything else short, and whatever stops a further click, raises
      :class:`PartialPointerGesture` with ``pointer_moved`` True, because the move is
      record 0; a rejected release raises it with the release's own held-button message.

    A raise from the batch leaves the count unknown, so the button is released as if it
    went down. What stops the first click with nothing sent is raised as it is.
    """
    flags = _MOUSE_FLAGS.get(button)
    if flags is None:
        raise ComputerUseUnsupported(f"unknown mouse button {button!r}")
    down, up = flags
    held = (f"{button} mouse button",)
    count = max(1, count)
    asked = served_call.current().press
    pressed = 0.0
    for sent in range(count):
        if sent:
            time.sleep(types.NEXT_CLICK_SETTLE_SECS)
        try:
            why = asked() if asked else None
            if sent and not why and time.monotonic() - pressed > _double_click_secs():
                why = _CLICK_TOO_LATE
            if why:
                raise ComputerUseError(why)
            click = [_move_to(x, y), _mouse_event(down), _mouse_event(up)]
            pressed = time.monotonic()
            try:
                accepted, error = _send(click)
            except Exception:
                _send_release([_mouse_event(up)], controls=held, gesture="click")
                raise
        except Exception as exc:
            if not sent:
                raise
            why = backend.failure_words("click", exc).rstrip(".")
            text = ERR_CLICKS_SENT.format(why=why, sent=sent, count=count)
            raise PartialPointerGesture(text, pointer_moved=True) from exc
        if accepted >= len(click):
            continue
        total = count * len(click)
        if accepted == sent == 0:
            raise ComputerUseUnsupported(_nothing_sent("click", total, error))
        # The press went out and its release did not: that button is held.
        if accepted == 2:
            try:
                _send_release([_mouse_event(up)], controls=held, gesture="click")
            except ComputerUseUnsupported as exc:
                raise PartialPointerGesture(str(exc), pointer_moved=True) from exc
        text = _ERR_CLICK_PRESSED if sent or accepted == 2 else _ERR_CLICK_NOT_PRESSED
        accepted += sent * len(click)
        raise PartialPointerGesture(
            text.format(accepted=accepted, total=total, error=error, button=button),
            pointer_moved=True,
        )


#: A drag whose first batch went out up to its move only: the button never went down.
_ERR_DRAG_NOT_PRESSED = (
    "the drag was only partly delivered (Windows accepted {accepted} of {total} input "
    "records, error {error}): the pointer moved to the start, but the {button} mouse "
    "button was not pressed, so nothing was dragged"
)
#: A drag whose travel Windows refused after its press went out: it stopped there, and
#: the button was released where the pointer last was.
_ERR_DRAG_SHORT = (
    "the drag was only partly delivered: Windows refused the move to point {refused} of "
    "the {total}-point path (error {error}), so the {button} mouse button was released at "
    "({x}, {y}), the last point the pointer reached, and the drop may have landed there"
)


def post_mouse_drag(
    start: "tuple[float, float]",
    end: "tuple[float, float]",
    *,
    button: str,
    points: "Sequence[tuple[float, float]] | None" = None,
) -> None:
    """Press at *start*, travel through *points*, release at the end, with the REAL cursor.

    *points* is the whole path including both endpoints; ``None`` means the
    two-point form ``(start, end)``. ``start`` and ``end`` are still taken
    separately, and are what the press and the release are aimed at, so a caller that
    passes a path cannot accidentally press somewhere the confinement check did not
    authorize.

    **Each path point is submitted as its OWN ``SendInput`` call, and that is the
    difference between drawing a curve and drawing a polyline.** It looks like the
    opposite of what :func:`_send`'s docstring asks for, so the measurement is worth
    stating: 65 move records in one batch drew a visibly corner-y polyline, while the
    same 65 points as 65 separate calls drew a smooth curve. A ``WH_MOUSE_LL`` hook
    counted 65 of 65 events reaching the queue in BOTH shapes, so nothing is dropped:
    Windows synthesizes ``WM_MOUSEMOVE`` from queue *state* when the target's message
    pump asks, rather than queueing one message per injected event, so a single batch
    mutates the cursor position many times before the target samples it even once.
    Separate calls yield between them, which is what lets the pump observe the
    intermediate positions. An inter-call *sleep* was measured to add nothing (0ms, 2ms
    and 8ms drew identically), so there is none: it would only cost wall-clock while the
    operator's mouse button is held.

    **The press and the release are each AIMED, in one batch with their own move.** The
    press is ``[move(start), down]`` and the release is ``[move(point), up]``, where the
    point is the last one the pointer reached: ``end`` when the whole path went out. A
    bare ``up`` record carries no coordinate, so it releases wherever the cursor happens
    to be when the OS processes it, and with the path submitted as N separate calls there
    are N yield points where a foreign mouse move (the operator's own hand, another
    injector) can land before the release. A release is where a DROP lands, and every
    path point is one ``hwnd_owns_point`` authorized, so re-aiming immediately before the
    ``up`` keeps the drop on the path that was checked and adds no motion the travel did
    not make. It costs one extra record.

    **The button is released once its press went out, and only then.** A mouse button
    left down is a stuck button on the operator's real mouse, and every subsequent motion
    of their own hand becomes a drag, which on a file manager moves their files. An up
    for a press that never went out would instead release the operator's own physical
    hold of that button. ``SendInput`` inserts a prefix and returns NORMALLY, so the
    counts decide:

    * the press batch inserted nothing: nothing is released, and
      :class:`ComputerUseUnsupported` says nothing was sent, the pointer did not move and
      why Windows refused it;
    * the press batch inserted its move only: nothing is released, and
      :class:`PartialPointerGesture` says the button was never pressed;
    * the press went out: the travel stops at the first move Windows refuses, the
      release runs in a ``finally`` aimed at the last point that went out, and a short
      travel raises :class:`PartialPointerGesture` naming that point. A travel point that
      raises is one too, saying that a part was sent, and so is a release that refuses,
      carrying that refusal's message.

    Every :class:`PartialPointerGesture` here has ``pointer_moved`` True: the press
    batch's move went out. A raise from the press batch leaves its count unknown, so the
    button is released as if it went down. The press's move is built BEFORE anything is
    sent, and the release reuses a move record already sent, so building the release
    cannot fail once a press went out.

    Whether the call may still act is asked right before the press (``served_call.check``):
    one that asked nobody has looked at the control there first, which waits for the app.
    Right before that it looks once more, at both ends, as :func:`post_mouse_click` does at
    its point (``served_call.ServedCall.press``).
    """
    flags = _MOUSE_FLAGS.get(button)
    if flags is None:
        raise ComputerUseUnsupported(f"unknown mouse button {button!r}")
    down, up = flags
    path = list(points) if points else [start, end]
    # The endpoints are the caller's, not the path's: they are the two points
    # ``hwnd_owns_point`` authorized for the press and the release specifically, so a
    # path whose own ends drifted by a float epsilon must not move them.
    path[0], path[-1] = start, end

    # The last move record that went out, which aims the release. Built before anything
    # is sent: ``_move_to`` normalizes against the virtual screen and raises on a zero
    # extent, and nothing is held yet.
    aim = _move_to(*path[0])
    button_up = _mouse_event(up)
    # The aiming move holds nothing, so only the button is named if the release fails.
    held = ("", f"{button} mouse button")
    # The aim and the press in one batch (see _send: nothing may interleave between
    # them), then one call per remaining point, then the aimed release.
    press = [aim, _mouse_event(down)]
    asked = served_call.current().press
    if asked and (why := asked()):
        raise ComputerUseError(why)
    served_call.check()
    try:
        accepted, error = _send(press)
    except Exception:
        _send_release([aim, button_up], controls=held, gesture="drag", atomic=True)
        raise
    if accepted == 0:
        raise ComputerUseUnsupported(_nothing_sent("drag", len(press), error))
    if accepted < len(press):
        raise PartialPointerGesture(
            _ERR_DRAG_NOT_PRESSED.format(
                accepted=accepted, total=len(press), error=error, button=button
            ),
            pointer_moved=True,
        )
    reached = 0
    try:
        try:
            for index in range(1, len(path)):
                move = _move_to(*path[index])
                sent, error = _send([move])
                if sent < 1:
                    break
                aim, reached = move, index
        except Exception as exc:
            why = backend.failure_words("drag", exc).rstrip(".")
            text = ERR_PARTLY_SENT.format(why=why, gesture="drag")
            raise PartialPointerGesture(text, pointer_moved=True) from exc
        finally:
            # A failed release raising from ``finally`` replaces whatever the travel
            # raised, and that precedence is deliberate: a held button is worse than a
            # failed drag and is the condition the operator has to act on.
            #
            # ``atomic`` because the two records are not independent: the move is what
            # aims the up. A tail-only retry after a partial acceptance would resend the
            # bare ``up`` and give back exactly the unaimed release this batch prevents.
            _send_release([aim, button_up], controls=held, gesture="drag", atomic=True)
    except ComputerUseUnsupported as exc:
        raise PartialPointerGesture(str(exc), pointer_moved=True) from exc
    if reached < len(path) - 1:
        x, y = path[reached]
        raise PartialPointerGesture(
            _ERR_DRAG_SHORT.format(
                refused=reached + 2,
                total=len(path),
                error=error,
                button=button,
                x=int(x),
                y=int(y),
            ),
            pointer_moved=True,
        )


# ── Whether a window takes input, and which window holds it ──
#
# A modal dialog (Save As, a message box) disables the window that owns it until it
# closes. These two reads find that dialog for ``apps_windows.blocking_window``, and the
# third tells ``snapshot_windows`` which top-level window an element stands for; none
# moves, focuses or changes anything. Not in ``__all__``: facade names, read as
# ``windows_ffi.<name>`` like every owner's.


def window_is_disabled(hwnd: int) -> bool:
    """Whether the window *hwnd* carries ``WS_DISABLED``, so it takes no click."""
    style = _libraries()["user32"].GetWindowLongW(ctypes.c_void_p(int(hwnd)), GWL_STYLE)
    # ``c_long``: a style with its top bit set reads negative, and ``&`` on a negative
    # int keeps the two's complement bits, so the test holds either way.
    return bool(int(style) & WS_DISABLED)


def window_root_owner(hwnd: int) -> int:
    """The window at the end of *hwnd*'s owner chain, *hwnd* when nothing owns it, 0 on failure."""
    owner = _libraries()["user32"].GetAncestor(ctypes.c_void_p(int(hwnd)), GA_ROOTOWNER)
    return int(owner or 0)


def window_top_level(hwnd: int) -> int:
    """The top-level window holding *hwnd*, *hwnd* when it is one, 0 on failure.

    ``window_root`` answers *hwnd* itself on failure too, which reads as a top-level
    window; ``snapshot_windows`` needs the two told apart.
    """
    root = _libraries()["user32"].GetAncestor(ctypes.c_void_p(int(hwnd)), GA_ROOT)
    return int(root or 0)


__all__ = [
    "CACHED_WALK_PROPERTIES",
    "E_ACCESSDENIED",
    "MAX_WALK_SECS",
    "ExpandCollapseState_Collapsed",
    "ExpandCollapseState_Expanded",
    "ExpandCollapseState_LeafNode",
    "ScrollAmount_LargeDecrement",
    "ScrollAmount_LargeIncrement",
    "ScrollAmount_NoAmount",
    "WalkResult",
    "do_default_action",
    "expand_collapse_state",
    "expand_element",
    "invoke_element",
    "pattern",
    "pattern_action",
    "scroll_element",
    "select_element",
    "element_has_focus",
    "set_element_focus",
    "set_element_value",
    "toggle_element",
    "UIA_IsPasswordPropertyId",
    "VARIANT",
    "WindowInfo",
    "add_ref",
    "automation",
    "available",
    "bstr_value",
    "cached_prop",
    "create_cache_request",
    "dpi_awareness_scope",
    "element_from_hwnd",
    "is_secure_element",
    "libraries",
    "owned",
    "prop_value_ex",
    "release",
    "release_all",
    "reset_libraries",
    "release_all_clients",
    "reset_thread_state",
    "root_window_at_point",
    "root_window_beneath",
    "variant_value",
    "walk_bounded",
    "window_bounds",
    "window_class",
    "window_is_live",
    "window_is_minimized",
    "window_list",
    "window_is_on_screen",
    "window_pid",
    "window_render_scale",
    "window_root",
    "window_text",
]


# The owner modules, lowest layer first: the first one that binds a name answers a read
# of it. ``kiro_crew.computer_use.windows_ffi.<name>`` stays the import path and the patch
# surface for every name they define: a patch through this module reaches every owner that
# binds the name (see :mod:`kiro_crew._facade_mirror`).
_OWNERS = (
    "kiro_crew.computer_use.windows_ffi_com",
    "kiro_crew.computer_use.windows_ffi_uia",
    "kiro_crew.computer_use.windows_ffi_window",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name this module serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule

if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.computer_use.windows_ffi_com import (  # noqa: F401
        _FN_SPECS,
        _LIB_NAMES,
        _VTABLE,
        CLSCTX_INPROC_SERVER,
        COINIT_MULTITHREADED,
        DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE,
        DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
        DPI_AWARENESS_CONTEXT_SYSTEM_AWARE,
        DPI_AWARENESS_CONTEXT_UNAWARE,
        E_ACCESSDENIED,
        GUID,
        GUITHREADINFO,
        POINT,
        PROCESS_QUERY_LIMITED_INFORMATION,
        RECT,
        RPC_E_CHANGED_MODE,
        S_OK,
        UIA_CONNECTION_TIMEOUT_MS,
        UIA_E_ELEMENTNOTENABLED,
        UIA_E_TIMEOUT,
        UIA_TRANSACTION_TIMEOUT_MS,
        VARIANT,
        VT_ARRAY,
        VT_ARRAY_I4,
        VT_ARRAY_R8,
        VT_BOOL,
        VT_BSTR,
        VT_EMPTY,
        VT_I2,
        VT_I4,
        VT_I8,
        VT_NULL,
        VT_R8,
        VT_UNKNOWN,
        AutomationElementMode_Full,
        CLSID_CUIAutomation8_STR,
        CLSID_CUIAutomation_STR,
        ExpandCollapseState_Collapsed,
        ExpandCollapseState_Expanded,
        ExpandCollapseState_LeafNode,
        ExpandCollapseState_PartiallyExpanded,
        IID_IUIAutomation2_STR,
        IID_IUIAutomation_STR,
        ScrollAmount_LargeDecrement,
        ScrollAmount_LargeIncrement,
        ScrollAmount_NoAmount,
        ScrollAmount_SmallDecrement,
        ToggleState_Indeterminate,
        ToggleState_Off,
        ToggleState_On,
        TreeScope_Children,
        TreeScope_Descendants,
        TreeScope_Element,
        TreeScope_Subtree,
        UIA_BoundingRectanglePropertyId,
        UIA_ControlTypePropertyId,
        UIA_ExpandCollapseExpandCollapseStatePropertyId,
        UIA_ExpandCollapsePatternId,
        UIA_FullDescriptionPropertyId,
        UIA_HasKeyboardFocusPropertyId,
        UIA_HelpTextPropertyId,
        UIA_InvokePatternId,
        UIA_IsControlElementPropertyId,
        UIA_IsEnabledPropertyId,
        UIA_IsExpandCollapsePatternAvailablePropertyId,
        UIA_IsInvokePatternAvailablePropertyId,
        UIA_IsPasswordPropertyId,
        UIA_IsScrollPatternAvailablePropertyId,
        UIA_IsSelectionItemPatternAvailablePropertyId,
        UIA_IsTogglePatternAvailablePropertyId,
        UIA_LegacyIAccessiblePatternId,
        UIA_NamePropertyId,
        UIA_NativeWindowHandlePropertyId,
        UIA_RuntimeIdPropertyId,
        UIA_ScrollPatternId,
        UIA_ScrollPatternNoScroll,
        UIA_SelectionItemIsSelectedPropertyId,
        UIA_SelectionItemPatternId,
        UIA_TogglePatternId,
        UIA_ToggleToggleStatePropertyId,
        UIA_ValueIsReadOnlyPropertyId,
        UIA_ValuePatternId,
        UIA_ValueValuePropertyId,
        WindowInfo,
        _bind,
        _clients,
        _clients_generation,
        _clients_lock,
        _co_create,
        _create_client,
        _ct,
        _ensure_apartment,
        _failure,
        _fallback_logged,
        _guid,
        _is_iuiautomation2,
        _libs,
        _libs_lock,
        _set_timeouts,
        _thread_client,
        _thread_state,
        _VariantUnion,
        add_ref,
        automation,
        available,
        held_automation,
        libraries,
        logger,
        owned,
        release_all,
        release_all_clients,
        reset_libraries,
        reset_thread_state,
        vcall,
    )
    from kiro_crew.computer_use.windows_ffi_uia import (  # noqa: F401
        _VIEW_SCAN_SECS,
        CACHED_WALK_PROPERTIES,
        MAX_NUMBERS,
        MAX_WALK_SECS,
        UiaTimedOut,
        WalkResult,
        _answered,
        _any_has_children,
        _cached_children,
        _overlaps,
        _safearray_numbers,
        _variant,
        _with_children_in_view,
        bstr_value,
        cached_prop,
        create_cache_request,
        do_default_action,
        element_from_hwnd,
        element_has_focus,
        element_window_handle,
        expand_collapse_state,
        expand_element,
        invoke_element,
        is_secure_element,
        pattern,
        pattern_action,
        prop_value_ex,
        runtime_id,
        scroll_element,
        scroll_percent,
        select_element,
        set_element_focus,
        set_element_value,
        toggle_element,
        variant_value,
        walk_bounded,
    )
    from kiro_crew.computer_use.windows_ffi_window import (  # noqa: F401
        _NOT_ANSWERING_ERRORS,
        _OWNER_CHAIN_MAX_STEPS,
        _WINDOW_BENEATH_MAX_STEPS,
        DROPDOWN_LIST_WINDOW_CLASS,
        DWMWA_CLOAKED,
        ERROR_INSUFFICIENT_BUFFER,
        ERROR_TIMEOUT,
        GW_HWNDNEXT,
        GW_OWNER,
        GWL_EXSTYLE,
        IMAGE_PATH_CHARS,
        IMAGE_PATH_MAX_CHARS,
        MDT_EFFECTIVE_DPI,
        MENU_WINDOW_CLASS,
        MONITOR_DEFAULTTONEAREST,
        PARKED_CLOAKED,
        PARKED_MINIMIZED,
        RESPONSE_PROBE_MS,
        SMTO_ABORTIFHUNG,
        SMTO_BLOCK,
        WM_NULL,
        WS_EX_LAYERED,
        _exe_name,
        _image_path,
        _parked_reason,
        _thread_window_root,
        dpi_awareness_scope,
        root_window_at_point,
        root_window_beneath,
        window_bounds,
        window_class,
        window_is_cloaked,
        window_is_layered,
        window_is_live,
        window_is_minimized,
        window_is_on_screen,
        window_is_owned_by,
        window_list,
        window_menu_owner,
        window_pid,
        window_render_scale,
        window_responds,
        window_root,
        window_text,
        window_thread_active,
    )
