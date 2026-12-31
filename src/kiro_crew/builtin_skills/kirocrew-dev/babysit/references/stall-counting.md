# Counting the stall streak

Moved verbatim from the babysit skill's "Stall tripwire" section.

On a settled cycle (`0` or `20`), matching key increments the streak; a new key
sets it to 1. Three byte-identical settled keys with no push means stop and
escalate when nothing can be changed without a human. Apply a diagnosed fix
within authorization instead of waiting for this tripwire. Running (`10`) cycles
are skipped, not counted AND not reset; environment (`2`) escalates. The wall-clock
budget bounds a wait that never settles.

Exclude finding counts (rewording/rebuttals keep changing them) and thread counts
(unknown API results are not progress). Preserve both key and count through
compaction. A deliberate stop reason names success, the blocker or the terminal
state; merely exhausting a cap is never success.
