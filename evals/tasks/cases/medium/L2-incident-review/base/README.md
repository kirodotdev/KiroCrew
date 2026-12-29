# Checkout incident, 2026-02-17

Raw material for the postmortem.

- `logs/api.log`: every API response from 13:00 to 16:00:
  `<time> <host> <method> <path> <status> <latency>`.
- `logs/worker.log`: the order worker's queue depth, one line per minute.
- `logs/deploys.csv`: every deploy that day.
- `notes/oncall-chat.txt`: the on-call channel during the incident.
