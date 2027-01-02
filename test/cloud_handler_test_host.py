"""Host platform for offline cloud provisioner route tests."""

from kiro_crew.dashboard import handlers_cloud as hc


def pin_posix_host(monkeypatch):
    """Pin a POSIX platform for tests of the provisioner route logic.

    On Windows ``_guard()`` answers 400 before any handler runs; ``test_windows_rejected``
    overrides this fixture to assert that.

    ``hc.sys`` is the process-wide ``sys``. The teardown fixture imports numpy via the STT
    engine, which calls ``os.uname()`` when the platform reads ``linux``, so it is imported
    first under the real platform.
    """
    try:
        import kiro_crew.stt.engine  # noqa: F401
    except ImportError:
        pass
    monkeypatch.setattr(hc.sys, "platform", "linux")
