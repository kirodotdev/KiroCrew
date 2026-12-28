"""Credits and credit notes (docs/credits.md).

A ``credit`` row is a refund on its own: its amount counts against the month.
A ``credit_note`` row names an invoice (``ref``) and lowers that invoice's amount
before its tax is worked out, the way our Swiss customers' accounting expects.
"""

from __future__ import annotations

from ledger.rows import Row


def apply_credit_notes(rows: list[Row]) -> list[Row]:
    """*rows* with every credit note's amount taken off the invoice it names.

    The credit note rows stay in the list (they are counted as credits). Raises
    ValueError for a credit note whose invoice is not in *rows*, or that would take
    an invoice below zero.
    """
    by_id = {r.id: r for r in rows if r.kind == "invoice"}
    for row in rows:
        if row.kind != "credit_note":
            continue
        invoice = by_id.get(row.ref)
        if invoice is None:
            raise ValueError(f"credit note {row.id} names no invoice of this month: {row.ref!r}")
        if row.amount > invoice.amount:
            raise ValueError(f"credit note {row.id} is larger than invoice {invoice.id}")
        invoice.amount -= row.amount
        invoice.notes.append(f"lowered by {row.id}")
    return rows


def is_credit(row: Row) -> bool:
    """Whether *row* counts as a credit in the month's numbers."""
    return row.kind in ("credit", "credit_note")
