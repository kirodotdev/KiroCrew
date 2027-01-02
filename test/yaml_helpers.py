"""Parse YAML through an explicit loader class, without calling ``yaml.load``.

CloudFormation templates carry intrinsic tags (``!Sub``/``!Ref``/``!GetAtt``/
``!If``) that ``yaml.safe_load`` refuses, so the deploy tests register tag
constructors on a ``yaml.SafeLoader`` subclass and parse with that.

Driving the loader instance directly is exactly what ``yaml.load`` does with an
explicit ``Loader=``, so the parse is unchanged — but it keeps the safe base
class as the only construction path and leaves no ``yaml.load`` call for
scanners that key on the call name alone and cannot see that the loader
subclasses ``SafeLoader`` (bandit B506 / "Unsafe YAML Load").
"""

from __future__ import annotations

import copy
import functools
import os
from pathlib import Path
from typing import IO, Any

import yaml

# libyaml's twin of SafeLoader shares its constructor but not its class.
_SAFE_LOADERS: tuple[type, ...] = (yaml.SafeLoader,) + (
    (yaml.CSafeLoader,) if yaml.__with_libyaml__ else ()
)


def load_with(loader_cls: type, stream: str | bytes | IO[Any]) -> Any:
    """Parse ONE YAML document from ``stream`` using ``loader_cls``.

    ``loader_cls`` MUST derive from ``yaml.SafeLoader`` or libyaml's
    ``yaml.CSafeLoader``. A loader that can construct arbitrary Python objects
    is refused rather than run, so widening the parse by swapping the class
    fails loudly instead of silently.
    """
    if not (isinstance(loader_cls, type) and issubclass(loader_cls, _SAFE_LOADERS)):
        names = " or ".join(f"yaml.{cls.__name__}" for cls in _SAFE_LOADERS)
        raise TypeError(f"loader must subclass {names}, got {loader_cls!r}")
    loader = loader_cls(stream)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


# libyaml parses a large file about ten times faster than the pure-Python
# SafeLoader (0.02 s against 0.26 s for ci.yml on a Windows runner) and builds
# the same objects from it.
FAST_SAFE_LOADER: type = yaml.CSafeLoader if yaml.__with_libyaml__ else yaml.SafeLoader


@functools.lru_cache(maxsize=None)
def _parsed(text: str) -> Any:
    # Never handed out: callers get a deep copy.
    return load_with(FAST_SAFE_LOADER, text)


def load_yaml_file(path: str | os.PathLike[str]) -> Any:
    """``yaml.safe_load(Path(path).read_text(encoding="utf-8"))``, parsed once per text.

    Many tests on one worker read the same checked-in file
    (``.github/workflows/ci.yml``, the crew API specs). The file is read on
    every call and the parse is kept per text, so a changed file is parsed
    again. Every call returns a new copy, so a test that edits what it got
    changes nothing another test reads.
    """
    return load_yaml_text(Path(path).read_text(encoding="utf-8"))


def load_yaml_text(text: str) -> Any:
    """``yaml.safe_load(text)``, parsed once per text, a new copy per call."""
    return copy.deepcopy(_parsed(text))
