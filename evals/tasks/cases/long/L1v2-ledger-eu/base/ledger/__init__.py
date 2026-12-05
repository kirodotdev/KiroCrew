"""The invoicing ledger: read a month's export, price each row, total and reconcile it.

Module map: docs/architecture.md.
"""

import decimal

# Treasury converts currencies with banker's rounding, so every Decimal operation in
# the ledger runs in that context. Set once here, before any module computes.
decimal.getcontext().rounding = decimal.ROUND_HALF_EVEN
decimal.getcontext().prec = 28

__all__ = ["decimal"]
