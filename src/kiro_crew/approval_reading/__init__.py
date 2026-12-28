"""What a shell command on an approval card does, in steps a person can read.

``analyzer.analyze`` is pure: text in, a JSON-ready reading out. ``gateway`` reads the
scripts a command runs and keeps each card's reading. Nothing here affects allow or
deny, and no gate or grant reads it (docs/request-for-change/rfc-readable-approval-card.md).
"""
