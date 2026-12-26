"""The pane-relay capability store: lifetime, hard cap, hashed lookup, pruning.

The store is new in this change (RFC rfc-remote-crew-pane-relay, Phase 1a); on
the base the import raises, so each test resolves the store through ``_store``
and turns an absent store into an assertion failure rather than a collection
error.
"""

from __future__ import annotations


def _store():
    """The store class, or ``None`` on the base (before this change)."""
    try:
        from kiro_crew.dashboard.instance_pane_relay import PaneCapabilityStore

        return PaneCapabilityStore
    except (ImportError, AttributeError):
        return None


def _mint(store, **over):
    kw = dict(
        instance_id="cdd2",
        forward_generation=1234.5,
        forward_port=53900,
        pane_slot="slot-1",
        peer="ip:127.0.0.1",
        now=1000.0,
    )
    kw.update(over)
    return store.mint(**kw)


def test_a_minted_capability_looks_up_to_its_binding():
    cls = _store()
    assert cls is not None, "PaneCapabilityStore is absent"
    store = cls()
    cap = _mint(store)

    entry = store.lookup(cap, now=1000.0)
    assert entry is not None
    assert entry.instance_id == "cdd2"
    assert entry.forward_generation == 1234.5
    assert entry.forward_port == 53900
    assert entry.pane_slot == "slot-1"
    assert entry.peer == "ip:127.0.0.1"


def test_an_unknown_capability_is_none():
    cls = _store()
    assert cls is not None, "PaneCapabilityStore is absent"
    store = cls()
    _mint(store)

    assert store.lookup("not-a-real-capability", now=1000.0) is None


def test_a_capability_lapses_after_its_ttl():
    cls = _store()
    assert cls is not None, "PaneCapabilityStore is absent"
    store = cls()
    cap = _mint(store, now=1000.0)

    # Live just before the 15-minute mark, gone just after it.
    assert store.lookup(cap, now=1000.0 + 15 * 60 - 1) is not None
    assert store.lookup(cap, now=1000.0 + 15 * 60 + 1) is None


def test_a_capability_never_outlives_its_one_hour_hard_cap():
    cls = _store()
    assert cls is not None, "PaneCapabilityStore is absent"
    store = cls()
    cap = _mint(store, now=1000.0)

    # Even an entry whose 15-minute window has been written forward cannot read
    # as live past the 1-hour hard cap: is_live requires BOTH bounds.
    entry = store.lookup(cap, now=1000.0)
    assert entry is not None
    entry.expires_at = 1000.0 + 2 * 60 * 60  # push the soft window past the cap
    assert store.lookup(cap, now=1000.0 + 60 * 60 + 1) is None


def test_lapsed_entries_are_dropped_from_the_store():
    cls = _store()
    assert cls is not None, "PaneCapabilityStore is absent"
    store = cls()
    cap = _mint(store, now=1000.0)
    assert len(store) == 1

    store.lookup(cap, now=1000.0 + 60 * 60 + 1)
    assert len(store) == 0


def test_the_plaintext_capability_is_not_a_store_key():
    cls = _store()
    assert cls is not None, "PaneCapabilityStore is absent"
    store = cls()
    cap = _mint(store)

    # A store dump reveals only hashes, never a live capability.
    assert cap not in store._by_hash


def test_a_second_mint_prunes_a_lapsed_entry():
    cls = _store()
    assert cls is not None, "PaneCapabilityStore is absent"
    store = cls()
    _mint(store, now=1000.0)
    assert len(store) == 1

    # A later mint prunes the first, lapsed capability, so an abandoned one that
    # is never looked up cannot sit in the store until the gateway restarts.
    _mint(store, now=1000.0 + 60 * 60 + 1)
    assert len(store) == 1


def test_renew_extends_the_same_secret_in_place_keeping_the_hard_deadline():
    cls = _store()
    assert cls is not None, "PaneCapabilityStore is absent"
    store = cls()
    cap = _mint(store, now=1000.0)  # soft = 1000+900, hard = 1000+3600

    # Renew near the 15-minute soft expiry.
    now = 1000.0 + 14 * 60
    out = store.renew(cap, now=now)
    assert out is not None
    soft_secs, hard_secs = out
    # The SAME secret still validates: the loaded pane's every request path carries
    # it, so renewal must not revoke it (that would 404 the pane using it).
    renewed = store.lookup(cap, now=now)
    assert renewed is not None
    assert renewed.expires_at == now + 15 * 60  # a fresh soft window
    # The hard deadline is carried forward, never reset to now + 3600.
    assert renewed.hard_expires_at == 1000.0 + 60 * 60
    assert round(soft_secs) == 15 * 60
    assert round(hard_secs) == round(60 * 60 - 14 * 60)
    # Same binding as the original.
    assert renewed.instance_id == "cdd2" and renewed.forward_port == 53900
    # And the store did not grow a second entry for the renewal.
    assert len(store) == 1


def test_renew_cannot_push_the_soft_expiry_past_the_hard_deadline():
    cls = _store()
    assert cls is not None, "PaneCapabilityStore is absent"
    store = cls()
    cap = _mint(store, now=1000.0)  # hard deadline = 1000 + 3600

    # Renew in a chain, each time just before the soft window lapses, until we are
    # within one soft TTL of the hard deadline. The last renewal's soft window
    # would reach past the 60-minute hard deadline, so it is clamped to it.
    now = 1000.0
    for _ in range(4):  # ~14m, ~28m, ~42m, ~56m
        now += 14 * 60
        out = store.renew(cap, now=now)
        assert out is not None, f"renew lapsed unexpectedly at {now - 1000.0}s"
    renewed = store.lookup(cap, now=now)
    assert renewed is not None
    assert renewed.expires_at == 1000.0 + 60 * 60  # clamped to the hard deadline
    soft_secs, hard_secs = out
    assert round(soft_secs) == round(hard_secs)  # nothing left past the hard cap


def test_renew_refuses_a_capability_past_its_hard_deadline():
    cls = _store()
    assert cls is not None, "PaneCapabilityStore is absent"
    store = cls()
    cap = _mint(store, now=1000.0)

    # Past the 1-hour hard cap: renewal is refused, so a long-open pane cannot
    # extend relay authority forever by renewing. The pane then re-mints (which
    # the server allows only while the forward is up).
    assert store.renew(cap, now=1000.0 + 60 * 60 + 1) is None


def test_renew_refuses_a_lapsed_capability():
    cls = _store()
    assert cls is not None, "PaneCapabilityStore is absent"
    store = cls()
    cap = _mint(store, now=1000.0)
    # Past the soft window and never renewed: it is gone, and renewing cannot
    # resurrect it.
    assert store.renew(cap, now=1000.0 + 15 * 60 + 1) is None


def test_renew_refuses_an_unknown_capability():
    cls = _store()
    assert cls is not None, "PaneCapabilityStore is absent"
    store = cls()
    assert store.renew("not-a-real-capability", now=1000.0) is None


def test_the_store_holds_a_bounded_number_of_live_capabilities():
    from kiro_crew.dashboard import instance_pane_relay as mod

    store = _store()()
    first = _mint(store)
    caps = [_mint(store) for _ in range(mod.CAPABILITY_MAX_LIVE)]
    assert len(store) == mod.CAPABILITY_MAX_LIVE
    assert store.lookup(first, now=1000.0) is None, "the oldest is dropped past the bound"
    assert store.lookup(caps[-1], now=1000.0) is not None
