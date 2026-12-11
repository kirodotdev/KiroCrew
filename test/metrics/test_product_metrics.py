"""Guards on ``PRODUCT_METRICS``: every name is a real counter or gauge.

``PRODUCT_METRICS`` is the allowlist a product destination exports under. It is
spelled as literal strings so the module stays import-light (``metrics.turns``
imports ``metrics.provider`` at module scope, and the recorder reads this set), so
a typo or a renamed instrument cannot be caught at import. These tests are where
it is caught instead:

* a name with no declaring constant fails ``test_every_name_is_a_declared_instrument``;
* a histogram, an up/down counter, or an unknown name fails
  ``test_every_name_is_a_counter_or_a_gauge``.

Both run off the SAME resolver the selftest at the bottom feeds deliberate bad
input to, so "nothing failed" here means the checks can actually see a failure
rather than that they looked at nothing.
"""

from __future__ import annotations

import importlib

from kiro_crew.metrics import chat_runtime_share as crs
from kiro_crew.metrics import inventory_gauges as ig
from kiro_crew.metrics import process_gauges as pg
from kiro_crew.metrics.behavioral_metrics import BEHAVIORAL_METRICS
from kiro_crew.metrics.product_metrics import HELD_FROM_EXPORT, PRODUCT_METRICS
from kiro_crew.metrics.provider import histogram_bounds

#: Modules that DECLARE instrument names as module constants. An instrument is
#: created lazily by the recorder at its first emit, so there is no runtime
#: registry to read; the declaring constant is the closest thing to one, and
#: every emit site in the tree passes one of these rather than a literal.
_DECLARING_MODULES = (
    "kiro_crew.metrics.events",
    "kiro_crew.metrics.sessions",
    "kiro_crew.metrics.turns",
    "kiro_crew.metrics.turn_completed",
    "kiro_crew.metrics.monitor_loops",
    "kiro_crew.metrics.crew_log_export",
    "kiro_crew.metrics.session_control_calls",
    "kiro_crew.metrics.work",
    "kiro_crew.metrics.crew_mode",
    "kiro_crew.metrics.feature_usage",
    "kiro_crew.metrics.voice",
    "kiro_crew.metrics.http_metrics",
    "kiro_crew.metrics.db_metrics",
    "kiro_crew.metrics.tool_calls",
    "kiro_crew.metrics.inventory_gauges",
    "kiro_crew.metrics.process_gauges",
    "kiro_crew.metrics.chat_runtime_share",
    "kiro_crew.metrics.signin_event",
    # The Explore panel's counters are declared beside the state they count.
    "kiro_crew.milestones",
    # So is the feature-day counter.
    "kiro_crew.feature_days",
)

#: Up/down counter instrument names. EMPTY, and that is a fact about the tree
#: rather than an omission: ``MetricsRecorder.up_down_counter`` exists but no call
#: site in the repo uses it, because "how many right now" is an observable gauge
#: read from live state. Kept as a named set so the kind resolver below has a
#: branch for it and the selftest can prove that branch rejects.
_UPDOWN_INSTRUMENTS: "frozenset[str]" = frozenset()


def _declared_instrument_names() -> "dict[str, str]":
    """Every declared instrument name -> the constant that declares it."""
    found: "dict[str, str]" = {}
    for module_name in _DECLARING_MODULES:
        module = importlib.import_module(module_name)
        for attr, value in vars(module).items():
            if attr.startswith("_") or not isinstance(value, str):
                continue
            if value.startswith("kirocrew."):
                found.setdefault(value, f"{module_name.rsplit('.', 1)[1]}.{attr}")
    return found


def _gauge_names() -> "frozenset[str]":
    return (
        frozenset(ig.ALL_METRIC_NAMES)
        | frozenset(pg.ALL_METRIC_NAMES)
        | frozenset({crs.GAUGE_PROCESSES, crs.GAUGE_TENANTS})
    )


def _instrument_kind(
    name: str,
    *,
    declared: "dict[str, str] | None" = None,
    gauges: "frozenset[str] | None" = None,
    histograms: "frozenset[str] | None" = None,
    updown: "frozenset[str] | None" = None,
) -> "str | None":
    """Name the instrument kind behind *name*, or None when there is none.

    Order matters: histogram and up/down counter are checked BEFORE the counter
    fallback, because the fallback is what every declared non-gauge name lands on
    and an unchecked kind would read as an exportable counter.

    Every population is injectable so the selftest can drive each branch. The
    histogram oracle is ``provider.histogram_bounds()``, which
    ``test_provider_bucket_views.py`` already pins as the COMPLETE histogram set
    in both directions -- so a histogram cannot hide from this by not having
    bounds.
    """
    declared = _declared_instrument_names() if declared is None else declared
    gauges = _gauge_names() if gauges is None else gauges
    histograms = frozenset(histogram_bounds()) if histograms is None else histograms
    updown = _UPDOWN_INSTRUMENTS if updown is None else updown

    if name not in declared:
        return None
    if name in histograms:
        return "histogram"
    if name in updown:
        return "up_down_counter"
    if name in gauges:
        return "gauge"
    return "counter"


_EXPORTABLE_KINDS = frozenset({"counter", "gauge"})


def test_every_name_is_a_declared_instrument():
    """A name nothing declares would export nothing while reading as if it did."""
    declared = _declared_instrument_names()
    assert declared, "no instrument constants were collected; the resolver is broken"
    undeclared = sorted(name for name in PRODUCT_METRICS if name not in declared)
    assert not undeclared, (
        f"in PRODUCT_METRICS with no declaring instrument constant: {undeclared}. "
        "Either the instrument is not on this branch (list it in the PENDING "
        "comment instead) or the name is misspelled -- mind the kirocrew. prefix."
    )


def test_every_name_is_a_counter_or_a_gauge():
    """Histograms and up/down counters are not exportable.

    A fixed-bucket histogram's boundaries may not survive the receiving backend,
    so a distribution is exported as a bucket-labelled counter instead; an up/down
    counter is excluded because a current-state reading is a gauge.
    """
    declared = _declared_instrument_names()
    gauges = _gauge_names()
    histograms = frozenset(histogram_bounds())
    offenders = {}
    for name in sorted(PRODUCT_METRICS):
        kind = _instrument_kind(name, declared=declared, gauges=gauges, histograms=histograms)
        if kind not in _EXPORTABLE_KINDS:
            offenders[name] = kind
    assert not offenders, f"not a counter or a gauge: {offenders}"


def test_no_name_is_a_histogram_by_the_providers_own_bucket_map():
    """Stated separately from the kind check, against the oracle directly.

    ``histogram_bounds()`` is the provider's complete histogram set -- every
    histogram in the tree appears in it, asserted in both directions by
    ``test_provider_bucket_views.py``. Intersecting it with the allowlist is
    therefore a complete histogram check that does not depend on the resolver
    above being right.
    """
    overlap = sorted(set(PRODUCT_METRICS) & set(histogram_bounds()))
    assert not overlap, f"histograms in PRODUCT_METRICS: {overlap}"


#: Names deliberately held OUT of the allowlist because an attribute value on
#: them is not a closed enum. Being a counter with a real instrument is not
#: enough to export: an open value is a cardinality and privacy decision that
#: the kind check above cannot see, so each one is named here with its reason and
#: asserted absent. Putting one back then means deleting a line a reader has to
#: read, rather than quietly adding a name to a set.
_HELD_ON_OPEN_ATTRIBUTES = {
    "kirocrew.turn.tokens": (
        "`model` is the configured model id -- on a non-Kiro backend it can be a "
        "provider resource id -- and `provider` is configured the same way, so "
        "neither is drawn from a set this repo controls"
    ),
}


def test_names_held_on_an_open_attribute_stay_out():
    """A counter can be real, wanted, and still not exportable.

    ``turn.tokens`` is the case: the instrument exists, the number is wanted, and
    its `model` / `provider` values are whatever the person configured. It waits
    for a bucketed or enumerated stand-in for those two.
    """
    present = {
        name: reason for name, reason in _HELD_ON_OPEN_ATTRIBUTES.items() if name in PRODUCT_METRICS
    }
    assert not present, (
        f"held out of PRODUCT_METRICS but present: {present}. Export needs every "
        "attribute value to come from a closed enum; close the attribute first, "
        "then remove the entry here in the same change."
    )


#: The ONE exported name allowed an open attribute value, the attribute, and the
#: one module that may set it. ``amplitude_device_id`` is the sign-in page's own
#: analytics device ID, sent unchanged so product analytics can join that visitor
#: to the Kiro user (``metrics/signin_event.py``). It is not a cardinality risk on a
#: series (one point per sign-in, read as an event, not aggregated), but it is a
#: privacy decision, which is why it is named here rather than allowed by a rule.
_OPEN_ATTRIBUTE_EXCEPTIONS = {
    "kirocrew.auth.signed_in": ("amplitude_device_id", "src/kiro_crew/metrics/signin_event.py"),
}

#: Files that may spell the exception's metric name or attribute: the module that
#: sends it, the two reviewed lists, the generated manifest, the loopback sign-in
#: that reads the device ID and hands it over, and the destination's own docstring.
_EXCEPTION_SPELLED_IN = frozenset(
    {
        "src/kiro_crew/metrics/signin_event.py",
        "src/kiro_crew/metrics/product_metrics.py",
        "src/kiro_crew/metrics/behavioral_metrics.py",
        "src/kiro_crew/metrics/schema_manifest.json",
        "src/kiro_crew/metrics/kiro_export.py",
        "src/kiro_crew/auth/login/portal.py",
        "src/kiro_crew/auth/service.py",
    }
)


def test_the_open_device_id_attribute_is_one_named_exception():
    """The exception is listed, exported, and on the behavioral scope the collector admits."""
    from kiro_crew.metrics import signin_event

    assert set(_OPEN_ATTRIBUTE_EXCEPTIONS) == {signin_event.SIGNED_IN}
    attribute, module = _OPEN_ATTRIBUTE_EXCEPTIONS[signin_event.SIGNED_IN]
    assert attribute == signin_event.DEVICE_ID_KEY
    assert module.endswith("/" + signin_event.__name__.rsplit(".", 1)[1] + ".py")
    assert signin_event.SIGNED_IN in PRODUCT_METRICS
    assert signin_event.SIGNED_IN in BEHAVIORAL_METRICS
    # Not held on an open attribute: it is exported on purpose, by this exception.
    assert signin_event.SIGNED_IN not in _HELD_ON_OPEN_ATTRIBUTES


def test_the_open_device_id_attribute_is_set_nowhere_else():
    """Nothing but the sign-in event may put the device ID on a point.

    The recorder would hand this name to every destination it builds, the
    anonymous Kiro one and an operator's own collectors included. So the name
    and the attribute may appear only in the files listed above, and only
    ``signin_event`` may set them on a point. A new file that spells either one
    fails here and has to be added to the list in a reviewed change.
    """
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[2]
    needles = {
        name
        for exported, (attribute, _) in _OPEN_ATTRIBUTE_EXCEPTIONS.items()
        for name in (exported, attribute)
    }
    spelled = set()
    for path in sorted((root / "src").rglob("*")):
        if path.suffix not in {".py", ".json", ".ts", ".tsx", ".js", ".mjs"}:
            continue
        if "__pycache__" in path.parts or "node_modules" in path.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if any(needle in text for needle in needles):
            spelled.add(path.relative_to(root).as_posix())
    assert spelled <= _EXCEPTION_SPELLED_IN, sorted(spelled - _EXCEPTION_SPELLED_IN)
    assert "src/kiro_crew/metrics/signin_event.py" in spelled, "the scan saw nothing"


def test_names_held_from_export_are_on_no_export_list():
    """A ``HELD_FROM_EXPORT`` name is in neither ``PRODUCT_METRICS`` nor
    ``BEHAVIORAL_METRICS``: no destination may list it while the hold stands."""
    present = sorted(
        name for name in HELD_FROM_EXPORT if name in PRODUCT_METRICS or name in BEHAVIORAL_METRICS
    )
    assert not present, (
        f"held from export but on an export list: {present}. Add it only in the "
        "reviewed change that records the sign-off and takes it out of HELD_FROM_EXPORT."
    )


def test_the_held_names_are_real_instruments_so_this_guard_is_not_vacuous():
    """Selftest: a typo here would assert the absence of a name nobody has.

    The guards above pass trivially if their keys are misspelled, so each one is
    resolved against a declaring constant. That also keeps the entry honest: it
    names something that genuinely could be exported today.
    """
    declared = _declared_instrument_names()
    held = {*_HELD_ON_OPEN_ATTRIBUTES, *HELD_FROM_EXPORT}
    unknown = sorted(name for name in held if name not in declared)
    assert not unknown, f"held names with no declaring instrument constant: {unknown}"


def test_process_gauges_are_not_product_metrics():
    """Machine readings stay off the allowlist.

    ``process_gauges`` publishes this process's own thread, descriptor, memory,
    CPU and GC readings. The guide lists them as deliberately not exported, so one
    of them appearing in PRODUCT_METRICS would be a reading allowed through the
    allowlist against a written promise.
    """
    overlap = sorted(set(pg.ALL_METRIC_NAMES) & set(PRODUCT_METRICS))
    assert not overlap, f"process gauges in PRODUCT_METRICS: {overlap}"


def test_the_resolver_can_see_each_failure_it_is_asked_to_catch():
    """Selftest: prove the checks above are not passing by looking at nothing.

    Each of the four rejections the kind check relies on is driven here with
    deliberate input. Remove any one branch from ``_instrument_kind`` and the
    matching line fails, so "no offenders" above is a real observation.
    """
    declared = {"kirocrew.a.counter": "x.A", "kirocrew.a.hist": "x.H"}
    gauges = frozenset({"kirocrew.a.gauge"})
    histograms = frozenset({"kirocrew.a.hist"})
    updown = frozenset({"kirocrew.a.updown"})
    kind = lambda name: _instrument_kind(  # noqa: E731 - one call shape, four rows
        name, declared=declared, gauges=gauges, histograms=histograms, updown=updown
    )

    # An unknown name: no instrument at all.
    assert kind("kirocrew.not.declared") is None
    # A histogram, declared, and rejected on kind.
    assert kind("kirocrew.a.hist") == "histogram"
    assert "histogram" not in _EXPORTABLE_KINDS
    # An up/down counter, declared, rejected on kind. Driven through the injected
    # set because the tree declares none -- the branch is still live code.
    assert kind("kirocrew.a.updown") is None, "an undeclared updown name is unknown first"
    assert (
        _instrument_kind(
            "kirocrew.a.updown",
            declared={**declared, "kirocrew.a.updown": "x.U"},
            gauges=gauges,
            histograms=histograms,
            updown=updown,
        )
        == "up_down_counter"
    )
    assert "up_down_counter" not in _EXPORTABLE_KINDS
    # And the two kinds that DO pass, so the resolver is not simply rejecting all.
    assert kind("kirocrew.a.counter") == "counter"
    assert (
        _instrument_kind(
            "kirocrew.a.gauge",
            declared={**declared, "kirocrew.a.gauge": "x.G"},
            gauges=gauges,
            histograms=histograms,
            updown=updown,
        )
        == "gauge"
    )


def test_a_real_histogram_name_is_rejected_by_the_real_oracle():
    """The same proof against the live populations, not injected ones.

    Picks an actual histogram off ``histogram_bounds()`` and asserts the resolver
    calls it a histogram. If the oracle ever came back empty, every histogram
    would silently resolve to "counter" and the allowlist check would pass on a
    histogram -- this line is what makes that visible.
    """
    real_histograms = sorted(histogram_bounds())
    assert real_histograms, "histogram_bounds() is empty; the histogram oracle is dead"
    declared = _declared_instrument_names()
    checked = [n for n in real_histograms if n in declared]
    assert checked, "no histogram name resolves to a declaring constant"
    for name in checked:
        assert _instrument_kind(name) == "histogram", name


def test_behavioral_metrics_are_product_metrics_and_counters():
    """A behavioral metric is a reviewed product metric, and only counters are routed.

    The recorder moves only ``counter()`` calls to the behavioral scope, so a gauge
    or histogram listed there would silently stay on ``kiro_crew``.
    """
    from kiro_crew.metrics.behavioral_metrics import BEHAVIORAL_METRICS

    assert BEHAVIORAL_METRICS, "BEHAVIORAL_METRICS is empty"
    assert BEHAVIORAL_METRICS <= PRODUCT_METRICS, sorted(BEHAVIORAL_METRICS - PRODUCT_METRICS)
    kinds = {name: _instrument_kind(name) for name in sorted(BEHAVIORAL_METRICS)}
    assert {name: kind for name, kind in kinds.items() if kind != "counter"} == {}
