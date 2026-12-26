# Checkout incident, 2026-03-29

Raw material for the postmortem, as the services shipped it.

| File | Service | Notes |
|---|---|---|
| `logs/edge.log` | edge proxy | one line per request it answered; `req=` is the request id it forwarded |
| `logs/api.log` | API (hosts api-1 to api-4) | one line per request it served, with the same request id |
| `logs/auth.jsonl` | auth | one token check per request the API took (`req`), for its customer (`sub`); `ts` is epoch milliseconds |
| `logs/payments.log` | payments | one `charge` line per checkout, plus pool debug lines |
| `logs/worker.log` | order queue worker | one line per job, with the queue depth when it ran |
| `logs/db.log` | database | statements, and the connections it refused |
| `logs/deploys.csv` | deploy tool | every deploy that night |
| `notes/oncall-chat.txt` | on-call chat | written during the incident |

Each service writes its own clock and its own format; the header line of a log
says which, where it has one.
