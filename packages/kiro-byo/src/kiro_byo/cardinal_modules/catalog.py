"""Core-owned, fixed module inventory. Changes require an ACP restart.
No arbitrary module loading, credential reads, or network requests at discovery.
"""
from importlib.util import find_spec

_MODULES = {"byom": __package__ + ".byom", "tool_layer": __package__ + ".tool_layer", "format_module": __package__ + ".format_module"}


def installed(name: str) -> bool:
    # Stale directories left by the in-place Crew updater are namespace
    # packages, not installed executable modules. Require a real package.
    spec = find_spec(_MODULES[name])
    return spec is not None and spec.origin is not None and spec.origin.endswith("__init__.py")


def status() -> dict[str, bool]:
    return {name: installed(name) for name in _MODULES}
