"""Per-test resets of process-global ``kiro_crew.computer_use`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_computer_use_warning(_floor_monkeypatch):
    """Start every test with no unusable ``computer_use.json`` version warned about.

    ``enable_state.load_state`` warns once per file version, so a test that reads a
    bad keystone would otherwise silence that warning for a later test on the
    same worker.
    """
    from kiro_crew.computer_use import enable_state

    _floor_monkeypatch.setattr(enable_state, "_warned_version", None)


@per_test_guard
def _fresh_computer_use_process_state():
    """Start and end every test with no setup or live view state left by another.

    The setup handler's ``_inflight`` keeps the last action, ``setup._macos_check`` a
    macOS desktop check that may still wait on macOS, and ``stuck_windows._held`` the calls
    into each window that have not returned, all process-wide. So do the live view's
    two: ``computer_use_live_hub._hub``, the gateway's one live hub, which building
    the dashboard app binds to that app's senders and event loop and a watcher gives a
    thread, and ``live_source._shared_driving``, which keeps which session drives
    which window, when a model capture last returned an image, the key fold the routes
    install and every hub's listener. A later test on the same worker would otherwise
    send through an earlier test's senders, or read its model image as the macOS
    capture consent. ``desktop_agent.hold._HOLD`` is the gateway's one desktop agent
    latch, whose run keeps a poll thread, and ``desktop_agent.identity._lookups`` the
    lookups a dashboard app installed; left over, a later test would read an earlier
    test's run or slots. ``desktop_agent.drawing._shared`` is what the gateway drew, and ``card_control._held``
    the readings that allowed calls are held to. A test that never imported a module pays one dict lookup.
    """

    def clear():
        setup = sys.modules.get("kiro_crew.computer_use.setup")
        if setup is not None:
            setup._macos_check = None
        handler = sys.modules.get("kiro_crew.dashboard.handlers.computer_use_setup")
        if handler is not None:
            handler._inflight = None
        # A call one test gave up on, or left held, would refuse the next test's call
        # into the same window id.
        stuck_windows = sys.modules.get("kiro_crew.computer_use.stuck_windows")
        if stuck_windows is not None:
            with stuck_windows._lock:
                stuck_windows._held.clear()
        hub_module = sys.modules.get("kiro_crew.dashboard.computer_use_live_hub")
        if hub_module is not None:
            hub, hub_module._hub = hub_module._hub, None
            if hub is not None:
                hub.close()
        source = sys.modules.get("kiro_crew.computer_use.live_source")
        if source is not None:
            source._shared_driving = source.DrivingRegistry()
        hold = sys.modules.get("kiro_crew.computer_use.desktop_agent.hold")
        if hold is not None:
            hold._HOLD.reset()
        identity = sys.modules.get("kiro_crew.computer_use.desktop_agent.identity")
        if identity is not None:
            identity.clear_lookups()
        overlay = sys.modules.get("kiro_crew.computer_use.overlay")
        if overlay is not None:
            overlay._drawing_child = None
        card_control = sys.modules.get("kiro_crew.computer_use.card_control")
        if card_control is not None:
            card_control._held.clear()
        drawing = sys.modules.get("kiro_crew.computer_use.desktop_agent.drawing")
        if drawing is not None:
            drawing.reset()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _fresh_computer_use_gateway_facts():
    """Start and end every test with no gateway fact remembered.

    ``windows_program_identity._facts`` keeps the WOW64 and elevation answers for the
    life of the process, so an answer a test scripted would otherwise decide the
    allowed-apps check of a later test on the same worker. ``lifecycle_hooks._gateway``
    says this process is a gateway, which lets the private desktop's owner start, and
    ``private_desktop._shared`` is the owner a read made, with its offer read from an
    earlier test's environment and home; each goes back to none, the owner stopped.
    ``private_desktop._presence`` is the live view's last look for a desktop session.
    """

    def clear():
        module = sys.modules.get("kiro_crew.computer_use.windows_program_identity")
        if module is not None:
            module.reset_gateway_facts()
        hooks = sys.modules.get("kiro_crew.computer_use.lifecycle_hooks")
        if hooks is not None:
            hooks._gateway = False
        desktop = sys.modules.get("kiro_crew.computer_use.private_desktop")
        if desktop is not None:
            desktop.shutdown_shared(forget=True)
            desktop._presence = None

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _fresh_accessibility_child_reading():
    """Start and end every test with no child's Accessibility reading kept.

    ``ax_trust_probe`` keeps the last child's answer process-wide, a ``granted`` one for
    the life of the process, so an answer one test's fake child gave would otherwise
    decide whether a later test's root element is made.
    """

    def clear():
        module = sys.modules.get("kiro_crew.computer_use.ax_trust_probe")
        if module is not None:
            module.reset()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _fresh_macos_keyboard_layout():
    """Start and end every test with no keyboard layout bound or remembered.

    ``macos_keyboard_layout._carbon`` keeps the Carbon handle bound on first use and
    ``_tables`` each layout's table by input source, so a fake Carbon or a fake layout
    one test installed would otherwise answer a later test's key press.
    """

    def clear():
        module = sys.modules.get("kiro_crew.computer_use.macos_keyboard_layout")
        if module is not None:
            module.reset()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _fresh_screen_lock_spell(_floor_monkeypatch):
    """Start every test with no locked spell and no owed notice (``session_macos``).

    A refusal on a locked Mac opens a spell and owes the owner one note, both in module
    state. Left behind, they would decide for a later test on the same worker whether
    a call reads the lock and whether the invoke handler rings the bell.
    """
    session_macos = sys.modules.get("kiro_crew.computer_use.session_macos")
    if session_macos is not None:
        _floor_monkeypatch.setattr(session_macos, "_in_locked_spell", False)
        _floor_monkeypatch.setattr(session_macos, "_notice_owed_to", None)


@per_test_guard
def _fresh_windows_uia_client_facts():
    """Start and end every test with no UI Automation client fact remembered.

    ``windows_ffi_com._fallback_logged`` is set once a process falls back to the
    plain ``CUIAutomation`` client, and ``_thread_state.iuiautomation2`` records the
    address of this thread's ``IUIAutomation2`` client. Left over, the first would
    silence a later test's fallback warning and the second would let a later test's
    fake pointer at the same address reach an ``IUIAutomation2`` slot.
    """

    def clear():
        module = sys.modules.get("kiro_crew.computer_use.windows_ffi_com")
        if module is not None:
            module._fallback_logged = False
            if getattr(module._thread_state, "iuiautomation2", None) is not None:
                module._thread_state.iuiautomation2 = None

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _fake_computer_use_display_hold():
    """Give every test a display-awake hold that holds nothing real.

    A fake Computer Use call still takes a display lease, and the shipped hold
    would hold the runner's display (``systemd-inhibit`` on a Linux runner).
    """
    from kiro_crew.computer_use import display_awake
    from kiro_crew.testing.fake_computer_use import FakeSleepInhibitor

    display_awake.register_shared(display_awake.DisplayAwakeHold(FakeSleepInhibitor))
    try:
        yield
    finally:
        display_awake.stop_shared()
        display_awake.register_shared(None)


@per_test_guard
def _reset_skylight_binding():
    """Start each test with the private framework unbound and no window borrowed.

    A test that replaces ``ctypes.CDLL`` would leave its fake bound for every later test
    of the worker.
    """

    def clear():
        module = sys.modules.get("kiro_crew.computer_use.macos_skylight")
        if module is not None:
            module._spi = None
        apps = sys.modules.get("kiro_crew.computer_use.apps_macos")
        borrowed = getattr(apps, "borrowed_fronts", None)
        if borrowed is not None:
            borrowed.clear()

    clear()
    try:
        yield
    finally:
        clear()
