"""The destination of a markdown image, spelled for a test the way Crew's writers spell it.

A test that builds ``![alt](dest)`` from a ``tmp_path`` file splices a path the test does
not choose: the temp folder can hold a space, ``(`` or ``)``. A bare destination ends at a
space, a lone parenthesis breaks it, and on Windows a CommonMark reader drops the backslash
before ``.`` in a folder such as ``.kiro``. Every product writer of this markup
(``store_image_file``, the attachment rewrite, the screenshot hint, Telegram's upload note)
therefore goes through ``chat_attachments._encode_destination``, and a test's markup has to
go through it too, or the test reads a destination no writer produces.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from tmpdir_helpers import SHORT_TMP_PREFIX, short_tmp_base

from kiro_crew.chat_attachments import _encode_destination


def md_image_dest(path: str | os.PathLike[str], *, angle_wrapped: bool = False) -> str:
    """*path* as the destination of ``![alt](...)``, through the product's own encoder.

    A path holding a space, a parenthesis or an angle bracket comes back wrapped in
    ``<...>``, angle brackets are escaped, and a Windows path is written with ``/``. With
    *angle_wrapped*, the markup around the field already writes the ``<`` and ``>``, so only
    the part between them comes back: the path as the destination spells it, which is also
    what a reader hands on as the destination it parsed.
    """
    return _encode_destination(os.fspath(path), angle_wrapped=angle_wrapped)


def md_bare_image_dest(path: str | os.PathLike[str]) -> str:
    """*path* as a bare destination, for a test whose subject is the bare destination walk.

    The file name is written as given, so its own balanced parentheses reach the walk, and
    each parenthesis in the folder is escaped the CommonMark way. A bare destination ends at
    whitespace and no escape lets it hold one, so a file for it goes in
    :func:`bare_destination`.
    """
    spelled = md_image_dest(path, angle_wrapped=True)
    if any(char.isspace() for char in spelled):
        raise ValueError(f"a bare destination cannot hold whitespace: {spelled!r}")
    folder, separator, name = spelled.rpartition("/")
    return folder.replace("(", "\\(").replace(")", "\\)") + separator + name


@dataclass(frozen=True)
class BareDestination:
    """A whitespace-free logical destination and the test file it reaches."""

    logical_path: Path
    filesystem_path: Path


@contextlib.contextmanager
def bare_destination(tmp_path: Path, filename: str) -> Iterator[BareDestination]:
    """Build a balanced-parenthesis destination that remains executable under any temp root.

    A bare markdown destination cannot hold whitespace. When the run's short root is also
    whitespace-bearing, the test writes its fixture under ``tmp_path`` and passes a
    whitespace-free logical path through the parser. The caller maps the filesystem seam to
    ``filesystem_path`` so the assertion still exercises extraction or registration.
    """
    if not any(char.isspace() for char in os.fspath(tmp_path)):
        path = tmp_path / filename
        yield BareDestination(path, path)
        return
    base = short_tmp_base() or tempfile.gettempdir()
    if any(char.isspace() for char in base):
        logical_path = Path(os.path.abspath(os.sep)) / "kirocrew-bare-dest" / filename
        yield BareDestination(logical_path, tmp_path / filename)
        return
    with tempfile.TemporaryDirectory(prefix=f"{SHORT_TMP_PREFIX}bare-dest-", dir=base) as folder:
        path = Path(folder) / filename
        yield BareDestination(path, path)
