"""Watches: the gateway looks at something on an interval and wakes an agent on news.

A watch is a source (:mod:`.sources`), its settings, a target, an instruction and an
interval. Polling runs in the gateway with no model turn; only an item the watch has not
seen becomes a message, delivered like a webhook connection's
(``dashboard.webhook_delivery``). Spec: ``docs/system-specs/modules/event-watch.md``.
"""
