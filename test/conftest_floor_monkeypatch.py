"""Make ``monkeypatch.setattr`` on an instance undo cleanly when it shadowed a class attribute.

Part of the rootdir ``conftest.py``'s host-mutation floor, loaded by path like the other
``conftest_floor_*`` parts; see "the floor's own modules" there.

pytest's ``MonkeyPatch.setattr`` records ``getattr(target, name)`` as the value to put
back. When *target* is an instance and *name* lives only on its class (a method), that
value is a BOUND METHOD, and ``undo()`` sets it on the instance. The instance then keeps
an attribute it never had, which hides every later patch of that name on the class.
On a process singleton such as ``sel()`` that lasts for the rest of the xdist worker: a
later ``monkeypatch.setattr(SecurityEventLog, "log_api_access", MagicMock())`` records
nothing and its ``call_args`` stays ``None``, so the failure depends on which tests the
worker ran before.

The wrapper below changes one case only. When the instance's ``__dict__`` did not hold
*name* before the patch and does after it, the undo entry is recorded as "absent", so
``undo()`` deletes the attribute and the class attribute shows through again. Objects
with their own ``__setattr__`` or ``__delattr__`` (mocks, proxies) and every class,
module and ``__slots__`` target keep pytest's behaviour.
"""

from __future__ import annotations

import inspect
import types
from typing import Any

import pytest
from _pytest.monkeypatch import notset

# A second load of this file under another name must wrap pytest's method, not this wrapper.
_PYTEST_SETATTR = getattr(pytest.MonkeyPatch.setattr, "__wrapped__", pytest.MonkeyPatch.setattr)


def _plain_instance_dict(target: object) -> dict[str, Any] | None:
    """The instance ``__dict__`` a plain ``setattr`` writes, or ``None`` for any other target."""
    if inspect.isclass(target) or isinstance(target, types.ModuleType):
        return None
    kind = type(target)
    if kind.__setattr__ is not object.__setattr__ or kind.__delattr__ is not object.__delattr__:
        return None
    try:
        return vars(target)
    except TypeError:
        return None


def _setattr_without_leaving_a_shadow(
    self: pytest.MonkeyPatch, target: Any, name: Any = notset, value: Any = notset, raising: bool = True
) -> None:
    __tracebackhide__ = True
    instance_dict = _plain_instance_dict(target) if isinstance(name, str) else None
    was_absent = instance_dict is not None and name not in instance_dict
    _PYTEST_SETATTR(self, target, name, value, raising=raising)
    if not was_absent or instance_dict is None or name not in instance_dict:
        return
    recorded_target, recorded_name, _ = self._setattr[-1]
    if recorded_target is target and recorded_name == name:
        self._setattr[-1] = (target, name, notset)


_setattr_without_leaving_a_shadow.__wrapped__ = _PYTEST_SETATTR  # type: ignore[attr-defined]
pytest.MonkeyPatch.setattr = _setattr_without_leaving_a_shadow  # type: ignore[method-assign]
