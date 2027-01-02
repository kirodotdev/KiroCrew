"""The words ``facade_mirror_scan`` gives a guard to ask the corpus with: they hold every
spelling of what the guard looks for, and leave out the files that only look like it."""

from __future__ import annotations

from pathlib import Path

import pytest
from facade_mirror_scan import (
    MOCK_PATCH,
    from_import,
    words_mentioning,
    words_naming,
    words_reaching,
)
from source_corpus import texts_with

_TAKEN_FROM = (
    "from shop.orders.desk import bell\n",
    "from shop.orders.desk \\\n    import bell\n",
    "from shop . orders . desk import bell\n",
)
_RELATIVE = (
    "from . import desk\n",
    "from .import desk\n",
    "from .. \\\n    import till, desk as d\n",
)
_THROUGH_AN_ALIAS = "import shop.orders as o\no.desk.bell = 1\n"
_PUT_TOGETHER = 'name = "desk"\npatch(f"shop.orders.{name}.bell")\n'
_BY_ITS_NAME = 'import shop.orders as o\nsetattr(getattr(o, "desk"), "bell", 1)\n'
_BY_A_STAR = (
    "from shop.orders import *\ndesk.bell = 1\n",
    "from shop.orders import \\\n    *\ndesk.bell = 1\n",
)
_NAMES_IT = (
    "import shop.orders.desk as d\n",
    "x = shop.orders.desk\nimport os\n",
    "from shop.orders import desk\n",
    "from shop.orders import till, desk as d\n",
    "from shop.orders import (\n    till,  # a (comment)\n    desk,\n)\n",
    "from shop.orders import till, \\\n    desk\n",
    "from shop.orders import \\\n    (desk)\n",
    "from shop . orders import desk\n",
    "from shop import orders\norders.desk.bell = 1\n",
    "from shop import orders\norders.\\\n    desk.bell = 1\n",
    "from shop import orders\nd = (orders  # the shop's\n     .desk)\n",
    'patch("shop.orders.desk.bell")\n',
    'patch("shop.orders." "desk.bell")\n',
    'patch("shop.orders"\n      ".desk.bell")\n',
    'patch("shop.orders."  # why\n      f"desk.{name}")\n',
    'patch("shop.orders." + "desk.bell")\n',
)
_ONLY_LOOKS_LIKE_IT = (
    "from shop.orders import till\ndesk = 1\n",
    "from shop.orders import (till)\ndesk = 1\n",
    "from shop.orders.desk_parts import bell\n",
    'x = "the desk that takes orders"\n',
)
_IMPORTS_A_NAME = (
    "import shop.orders.desk.bell\n",
    "from shop.orders.desk.bell import ring\n",
    "from .desk import bell\n",
    "from ..desk.bell import ring\n",
    'import_module(".desk", __package__)\n',
    *_TAKEN_FROM,
)


@pytest.mark.parametrize(
    ("words", "held", "left_out"),
    [
        pytest.param(
            words_naming("shop.orders.desk"),
            _NAMES_IT,
            (
                _THROUGH_AN_ALIAS,
                _PUT_TOGETHER,
                _BY_ITS_NAME,
                *_TAKEN_FROM,
                *_RELATIVE,
                *_ONLY_LOOKS_LIKE_IT,
            ),
            id="a module",
        ),
        pytest.param(
            words_naming("shop.orders.desk", package_aliases=True),
            (_THROUGH_AN_ALIAS, _PUT_TOGETHER, *_RELATIVE, *_NAMES_IT),
            (*_TAKEN_FROM, "from .desk import bell\n", *_ONLY_LOOKS_LIKE_IT),
            id="a module under any name of its package",
        ),
        pytest.param(
            words_reaching("shop.orders.desk", "shop.stock.bench"),
            (
                _THROUGH_AN_ALIAS,
                _PUT_TOGETHER,
                _BY_ITS_NAME,
                *_BY_A_STAR,
                "from .bench import bell\n",
                *_NAMES_IT,
                *_IMPORTS_A_NAME,
                *_RELATIVE,
            ),
            ("desk = 1  # the desk\n", "from .desk_parts import bell\n", *_ONLY_LOOKS_LIKE_IT),
            id="two modules, or names in them",
        ),
        pytest.param(
            words_mentioning("shop.orders.desk", "shop.stock.bench"),
            (
                _THROUGH_AN_ALIAS,
                'o = import_module("shop.orders")\no.desk.bell = 1\n',
                'import_module(".desk", "shop.orders").bell = 1\n',
                "from shop.stock import bench\n",
                *_NAMES_IT,
                *_TAKEN_FROM,
            ),
            (_PUT_TOGETHER, "from .desk import bell\n", *_RELATIVE, *_ONLY_LOOKS_LIKE_IT),
            id="two modules the shared reader finds",
        ),
        pytest.param(
            (from_import("shop.orders.desk"),),
            _TAKEN_FROM,
            ("import shop.orders.desk as d\n", "from shop.orders.desk_parts import bell\n"),
            id="an importer of its names",
        ),
        pytest.param(
            (MOCK_PATCH,),
            ("patch('x.y')\n", "from mock import patch as p\n", "mock.patch.object(x, 'y')\n"),
            ("monkeypatch.setattr(x, 'y', 1)\n", "dispatch(x)\n", "patch_all(x)\npatched = 1\n"),
            id="a mock patch",
        ),
    ],
)
def test_the_words_hold_every_spelling_and_leave_out_the_rest(
    tmp_path: Path, words: tuple, held: tuple[str, ...], left_out: tuple[str, ...]
) -> None:
    for number, source in enumerate((*held, *left_out)):
        (tmp_path / f"case_{number}.py").write_text(source, encoding="utf-8")
    assert {text for _path, text in texts_with(*words, under=tmp_path)} == set(held)
