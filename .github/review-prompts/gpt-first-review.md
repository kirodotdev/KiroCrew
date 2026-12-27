
══════════════════════════════════════════════════════════════════
FIRST REVIEW: this review sets the list
══════════════════════════════════════════════════════════════════
No earlier completed review of this pull request is on record. The
blocking items of THIS review become the list the author works through.
A later review settles that list and reads only what the author changed
since; a defect in the code you read now, found later, will not block
unless it is a security, data-loss, crash or removed-guard defect. So
report everything that passes the BLOCK BAR now.

Several discovery passes ran on this diff with different lenses. In the
falsification pass, merge candidates that share one root cause, then
judge EVERY distinct candidate, and report all survivors in this review.
The bar does not move: more passes are for finding more real defects,
never for reporting weaker ones.
