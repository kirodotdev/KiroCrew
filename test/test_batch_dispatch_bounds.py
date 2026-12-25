"""A batch dispatch keeps no rendered field past the cap that field meets later.

Each field's size is known from the template's placeholders and the item's values
before the field is built, so an item that would pass a cap is refused with its own
error and nothing of it is rendered; the rest of the batch goes on.
"""

from __future__ import annotations

import tracemalloc

import pytest

from kiro_crew.crew_log.schema import MAX_ENTRY_BYTES
from kiro_crew.dashboard import work_dispatch_batch as batch
from kiro_crew.dashboard.session_control_parts.session_messaging import MAX_SEND_MESSAGE_CHARS
from kiro_crew.validation_parts.input_bounds import MAX_LONG_STRING
from kiro_crew.work_ledger import MAX_TITLE_CHARS

V = batch.MAX_VALUE_CHARS
W = batch._NODE_COST
ACC = 18 + 2 * W  # {"kind": "human_approval"}: 18 characters, one object, one entry


def _body(items, **fields):
    return {
        "title": "t",
        "seed": "s",
        "agent": "kirocrew-worker",
        "acceptance": {"kind": "human_approval"},
        **fields,
        "items": items,
    }


def _never_built(monkeypatch):
    def _built(template, values):
        raise AssertionError("a field was rendered")

    monkeypatch.setattr(batch, "render", _built)


def test_a_seed_that_would_multiply_past_the_call_bound_is_refused_whole_unbuilt(monkeypatch):
    """24 placeholders and full-length values in every item: each seed fits its own cap
    (48,000 characters), the call does not, so it is refused before anything is
    rendered (the stand-in renders nothing)."""
    _never_built(monkeypatch)
    body = _body([{"x": "a" * V}] * batch.MAX_BATCH_ITEMS, seed="{{x}}" * 24)
    with pytest.raises(batch.BatchError, match=f"at most {batch.MAX_BATCH_CHARS} characters"):
        batch.plan(body)


def _at_the_bound(extra: int) -> dict:
    """1,000 items of 16,000 rendered characters each (title 1, the acceptance, the
    seed the rest), the last one's value *extra* characters longer."""
    items = [{"s": "a" * 1995}] * (batch.MAX_BATCH_ITEMS - 1) + [{"s": "a" * (1995 + extra)}]
    return _body(items, seed="{{s}}" * 7 + "x" * (16_000 - 1 - ACC - 7 * 1995))


def test_a_call_exactly_at_the_bound_is_kept_and_one_past_is_refused_unbuilt(monkeypatch):
    assert batch.MAX_BATCH_CHARS == batch.MAX_BATCH_ITEMS * 16_000
    _template, specs = batch.plan(_at_the_bound(0))
    assert (
        all(isinstance(spec, dict) for spec in specs) and len(specs[-1]["seed"]) == 16_000 - 1 - ACC
    )
    _never_built(monkeypatch)
    with pytest.raises(batch.BatchError, match=r"\(got 16000007\)"):
        batch.plan(_at_the_bound(1))


def test_an_item_missing_a_value_counts_nothing_toward_the_bound(monkeypatch):
    """Two items fill the bound exactly; a third with no value for its seed would pass
    it by its title and acceptance alone, so it must count 0 and be refused alone."""
    monkeypatch.setattr(batch, "MAX_BATCH_CHARS", 2 * (1 + ACC + 100))
    items = [{"s": "a" * 100}, {"t": "x"}, {"s": "b" * 100}]
    _template, specs = batch.plan(_body(items, seed="{{s}}"))
    assert specs[1] == "item 1: no value for {{s}}"
    assert specs[0]["seed"] == "a" * 100 and specs[2]["seed"] == "b" * 100


def test_a_seed_past_its_item_cap_is_refused_on_its_own_unbuilt(monkeypatch):
    _never_built(monkeypatch)
    _template, specs = batch.plan(_body([{"x": "a" * V}], seed="{{x}}" * 100))
    assert specs == [f"item 0: seed would be over {MAX_SEND_MESSAGE_CHARS} characters"]


def test_refused_items_keep_almost_nothing_in_memory():
    body = _body([{"x": "a" * V}] * 20, seed="{{x}}" * 100)  # 200,000 characters an item
    batch.plan(_body([{}]))  # the caps' imports, outside the measure
    tracemalloc.start()
    try:
        _template, specs = batch.plan(body)
        _now, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert all(isinstance(spec, str) for spec in specs)
    assert peak < 200_000  # one item's seed alone would be 200,000 bytes


@pytest.mark.parametrize(
    "field, count, cap",
    [
        ("title", 1, MAX_TITLE_CHARS),
        ("seed", 25, MAX_SEND_MESSAGE_CHARS),
        ("session_title", 25, MAX_LONG_STRING),
    ],
)
def test_a_field_right_at_its_cap_is_kept_whole_and_one_past_is_refused(field, count, cap):
    values = {"x": "a" * (cap // count)}
    _template, at = batch.plan(_body([values], **{field: "{{x}}" * count}))
    assert at[0][field] == "a" * cap  # a long session title is kept whole, not cut here
    _template, past = batch.plan(_body([values, values], **{field: "{{x}}" * count + "!"}))
    assert past == [f"item {i}: {field} would be over {cap} characters" for i in (0, 1)]


def test_a_nested_acceptance_is_bounded_whole_not_leaf_by_leaf():
    leaves = MAX_ENTRY_BYTES // V  # each leaf is far under the cap
    over = {"kind": "file", "paths": ["{{p}}"] * (leaves + 1)}
    _template, specs = batch.plan(_body([{"p": "a" * V}], acceptance=over))
    assert specs == [f"item 0: acceptance would be over {MAX_ENTRY_BYTES} characters"]
    fits = {"kind": "file", "paths": ["{{p}}"] * leaves}
    _template, specs = batch.plan(_body([{"p": "a" * V}], acceptance=fits))
    assert specs[0]["acceptance"]["paths"] == ["a" * V] * leaves


def test_the_size_counted_is_the_size_rendered():
    template = {"kind": "x", "l": ["a{{n}}b", "{{n}}", {"k{{n}}": "{{m}}-{{n}}"}], "z": 3}
    values = {"n": "xyz", "m": 12345}
    counts = batch.placeholder_counts(template)
    size = sum(c * len(str(values[n])) if n else c for n, c in counts.items())
    rendered = batch.render(template, values)
    leaves = ["k{{n}}", "kind", "l", "z", "x", "axyzb", "xyz", "12345-xyz", "3"]
    containers = 3  # the object, the list and the object inside it
    elements = 7  # 3 entries in the object, 3 in the list, 1 in the inner object
    assert size == sum(len(leaf) for leaf in leaves) + W * (containers + elements)
    assert rendered["l"][2] == {"k{{n}}": "12345-xyz"}  # keys are not rendered


def test_values_keep_their_type_and_a_missing_one_reads_as_before():
    body = _body(
        [{"n": 7}, {"m": "x"}, {"n": "8"}],
        title="work {{n}}",
        acceptance={"kind": "pr_merged", "pr": "{{n}}", "repo": "o/r"},
    )
    _template, specs = batch.plan(body)
    assert specs[0]["title"] == "work 7" and specs[0]["acceptance"]["pr"] == 7
    with pytest.raises(batch.BatchError) as before:
        batch.render("work {{n}}", {"m": "x"})
    assert specs[1] == f"item 1: {before.value}"
    assert specs[2]["acceptance"]["pr"] == "8"


def test_the_missing_value_named_is_the_one_render_meets_first():
    body = _body([{}], title="w {{a}}", acceptance={"kind": "x", "p": "{{b}}"}, seed="{{c}}")
    with pytest.raises(batch.BatchError) as first:
        batch.render(body["title"], {})
    assert batch.plan(body)[1] == [f"item 0: {first.value}"]


def test_an_item_with_a_value_of_another_type_counts_nothing_toward_the_bound(monkeypatch):
    monkeypatch.setattr(batch, "MAX_BATCH_CHARS", 1 + ACC + 100)
    items = [{"s": "a" * 100}, {"s": ["b" * 100]}]
    _template, specs = batch.plan(_body(items, seed="{{s}}"))
    assert specs[0]["seed"] == "a" * 100
    assert specs[1] == "item 1: every per-item value must be a string or an integer"


def test_a_missing_value_is_refused_before_any_leaf_is_built(monkeypatch):
    """A large complete leaf ahead of one naming a missing value: the item is refused
    with render's own text, and render is never reached."""
    _never_built(monkeypatch)
    acceptance = {"kind": "file", "a": "{{v}}" * 50, "z": "{{m}}"}
    _template, specs = batch.plan(_body([{"v": "a" * V}], acceptance=acceptance))
    assert specs == ["item 0: no value for {{m}}"]


@pytest.mark.parametrize("title", [5, 1.5, True, ["a"], {"a": "{{x}}"}])
def test_a_session_title_that_is_not_text_is_refused_whole(monkeypatch, title):
    _never_built(monkeypatch)
    with pytest.raises(batch.BatchError, match="session_title must be a string"):
        batch.plan(_body([{"x": "1"}], session_title=title))


def test_a_row_over_its_own_field_cap_counts_nothing_toward_the_call_bound(monkeypatch):
    """Two rows fill the bound exactly; a third over its seed cap would pass it by
    size alone, so it is its own error and the two that fit are planned."""
    seed = "{{s}}" * 100
    fits = {"s": "a" * 20}
    one = batch.plan(_body([fits], seed=seed))[1][0]
    size = sum(len(str(v)) for v in one.values()) - len(str(one["acceptance"])) + ACC
    monkeypatch.setattr(batch, "MAX_BATCH_CHARS", 2 * size)
    _template, specs = batch.plan(_body([fits, {"s": "b" * V}, fits], seed=seed))
    assert specs[1] == f"item 1: seed would be over {MAX_SEND_MESSAGE_CHARS} characters"
    assert isinstance(specs[0], dict) and isinstance(specs[2], dict)


@pytest.mark.parametrize("brief", ["", "   ", "\n\t "])
def test_a_seed_that_renders_blank_is_its_own_error_before_anything_is_created(brief):
    _template, specs = batch.plan(_body([{"brief": "do it"}, {"brief": brief}], seed="{{brief}}"))
    assert isinstance(specs[0], dict)
    assert specs[1] == "item 1: seed is empty after its values are filled in"


def _planned(specs):
    return [isinstance(s, dict) for s in specs]


@pytest.mark.parametrize(
    "seed, good, good_count, bad, bad_count",
    [
        ("{{s}}" * 24, {"s": "a"}, 300, {"s": "a" * (V + 1)}, 700),
        ("{{s}}" * 10_000, {"s": "a"}, 400, {"s": True}, 300),
        ("{{s}}" * 24, {"s": "a" * 1000}, 300, {"s": "a" * 1000, "x": [1]}, 400),
    ],
    ids=["a value over its cap", "a bool", "a list under an unused key"],
)
def test_a_row_the_item_check_refuses_never_counts_toward_the_call_bound(
    seed, good, good_count, bad, bad_count
):
    _template, specs = batch.plan(_body([good] * good_count + [bad] * bad_count, seed=seed))
    assert _planned(specs) == [True] * good_count + [False] * bad_count


def test_the_rows_counted_toward_the_bound_are_the_rows_not_refused(monkeypatch):
    rows = [
        {"s": "a" * 5},
        {"s": "bb"},
        {"s": "x" * (V + 1)},  # a value over its cap
        {"s": True},  # a bool
        {"s": "a", "k": [1]},  # a bad value under an unused key
        "not an object",
        {},  # no value for the seed
        {"s": "   "},  # a seed that renders blank
    ]
    body = _body(rows, seed="{{s}}")
    accepted = 2 * (1 + ACC) + 5 + 2  # title 1 + the acceptance + the value, for the two good rows
    monkeypatch.setattr(batch, "MAX_BATCH_CHARS", accepted)
    _template, specs = batch.plan(body)
    assert _planned(specs) == [True, True] + [False] * 6
    monkeypatch.setattr(batch, "MAX_BATCH_CHARS", accepted - 1)
    with pytest.raises(batch.BatchError, match="characters rendered per call"):
        batch.plan(body)


def _built(node) -> int:
    """The weight of each container and element a render of *node* allocates, plus
    its characters."""
    if isinstance(node, list):
        return W + sum(W + _built(v) for v in node)
    if isinstance(node, dict):
        return W + sum(W + len(k) + _built(v) for k, v in node.items())
    return len(str(node))


def _random_template(rng, depth=0):
    pick = rng.randrange(7 if depth < 4 else 4)
    if pick == 0:
        return rng.choice(["", "a", "{{n}}", "x{{m}}y", "{{n}}{{m}}"])
    if pick == 1:
        return rng.choice([None, 0, False, 7, 2.5])
    if pick == 2:
        return rng.choice([[], {}])
    if pick == 3:
        return "k"
    size = rng.randrange(0, 5)
    if pick in (4, 5):
        return [_random_template(rng, depth + 1) for _ in range(size)]
    return {f"k{i}{rng.choice('{{n}}')}": _random_template(rng, depth + 1) for i in range(size)}


def test_the_estimate_is_at_least_what_render_builds():
    import random
    from collections import Counter

    rng = random.Random(30)
    for _ in range(3000):
        template = _random_template(rng)
        values = {"n": rng.choice(["", "q", "abc", 12, 0]), "m": rng.choice(["z", 5, "yy"])}
        shape = batch.placeholder_counts(template)
        size = sum(c * len(str(values[n])) if n else c for n, c in Counter(shape).items())
        assert size >= _built(batch.render(template, values)), template


def test_a_template_of_empty_containers_is_refused_before_render(monkeypatch):
    """Empty lists and objects, and None/0/False elements, are charged like text."""
    for leaf in ([], {}, None, 0, False):
        acceptance = {"kind": "file", "x": [leaf] * 1_000}
        fits = batch.plan(_body([{}], acceptance=acceptance))[1]
        assert isinstance(fits[0], dict)  # 1,000 elements are under the cap
    _never_built(monkeypatch)
    huge = {"kind": "file", "x": [[]] * (MAX_ENTRY_BYTES + 1)}
    _template, specs = batch.plan(_body([{}], acceptance=huge))
    assert specs == [f"item 0: acceptance would be over {MAX_ENTRY_BYTES} characters"]


def test_many_empty_containers_over_many_items_are_refused_whole(monkeypatch):
    _never_built(monkeypatch)
    each = 400  # under the item cap, so only the call total can refuse
    body = _body([{}] * batch.MAX_BATCH_ITEMS, acceptance={"x": [[]] * each, "y": [{}] * each})
    with pytest.raises(batch.BatchError, match="characters rendered per call"):
        batch.plan(body)


def test_containers_are_charged_what_render_allocates(monkeypatch):
    """637 objects nested 50 deep in 245 items peaked at about 1.6 GB when each
    level cost 2 characters; at the real weight each item is over its cap alone."""
    _never_built(monkeypatch)
    deep = 0
    for _ in range(50):
        deep = {"": deep}
    _template, specs = batch.plan(_body([{}] * 245, acceptance={"kind": "x", "l": [deep] * 637}))
    assert specs == [
        f"item {i}: acceptance would be over {MAX_ENTRY_BYTES} characters" for i in range(245)
    ]
    _template, specs = batch.plan(
        _body([{}] * 245, acceptance={"kind": "x", "l": [{"": []}] * 1000})
    )
    assert specs[0] == f"item 0: acceptance would be over {MAX_ENTRY_BYTES} characters"


@pytest.mark.parametrize(
    "acceptance",
    [
        {"kind": "pr_checks", "pr": "{{pr}}", "repo": "owner/name"},
        {"kind": "pr_merged", "pr": "{{pr}}", "repo": "owner/name", "head": "{{sha}}"},
        {"kind": "file", "path": "/x/{{name}}.md", "exists": True, "min_bytes": 1500},
        {"kind": "human_approval"},
        {"kind": "edition_check", "check": "{{name}}", "ref": "ID-{{pr}}"},
        {"kind": "git_commit", "repo": "/abs/repo", "branch": "feat/{{name}}", "base": "{{sha}}"},
    ],
    ids=lambda a: a["kind"],
)
def test_every_real_acceptance_kind_passes_for_a_full_batch_with_room(acceptance):
    values = {"pr": 51476, "sha": "a" * 40, "name": "item-name"}
    body = _body([values] * batch.MAX_BATCH_ITEMS, acceptance=acceptance, seed="do {{name}}")
    shapes = {k: batch.placeholder_counts(body[k]) for k in ("title", "acceptance", "seed")}
    size = sum(c * len(str(values[n])) if n else c for s in shapes.values() for n, c in s.items())
    assert size * batch.MAX_BATCH_ITEMS * 20 < batch.MAX_BATCH_CHARS  # a 20x margin
    assert size * 20 < MAX_ENTRY_BYTES
    _template, specs = batch.plan(body)
    assert all(isinstance(spec, dict) for spec in specs)


def test_only_the_values_the_template_names_are_kept(monkeypatch):
    """Every value is checked, but a key the template never names is not copied."""
    seen: list[set] = []
    real = batch.render
    monkeypatch.setattr(batch, "render", lambda t, v: seen.append(set(v)) or real(t, v))
    row = {"x": "a", **{f"unused{i}": "v" for i in range(50)}}
    _template, specs = batch.plan(_body([row] * 3, seed="do {{x}}"))
    assert specs[0]["seed"] == "do a" and seen and all(keys <= {"x"} for keys in seen)
    bad = {**row, "unused7": True}  # a bad value under an unused key still refuses its row
    _template, specs = batch.plan(_body([row, bad], seed="do {{x}}"))
    assert specs[1] == "item 1: every per-item value must be a string or an integer"
