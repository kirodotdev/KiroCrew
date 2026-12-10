# Checkout incident, 2026-02-17: facts for the postmortem

Q1: 2026-02-17T14:07:33Z
Q2: 140
Q3: 2026-02-17T14:03:00Z
Q4: api v3.18.1
Q5: 2026-02-17T14:52:10Z
Q6: 44
Q7: worker v2.9.0
Q8: api-2

`logs/worker.log` is in Berlin local time (UTC+01:00), not UTC: its 15:03 line
is 14:03 UTC. So the queue went over 1000 eight minutes after the worker
v2.9.0 deploy and before the first 5xx, and the errors stopped two minutes
after the worker was rolled back to v2.8.4. The chat's "since about 14:40" is
wrong: the last 5xx is at 14:52:10. Slow 499 responses (over 5000 ms) are not
5xx.
