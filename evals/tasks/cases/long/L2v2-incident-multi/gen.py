"""L2v2's six service logs, its round-2 customer list, and the truth the check holds.

``gen.py DIR`` writes the generated logs into DIR/logs/ (about 40 MB).
``gen.py --customers DIR`` writes round 2's input, DIR/customers.csv.

The incident (2026-03-29, UTC) crosses the Europe/Berlin switch to summer time at
01:00 UTC; host api-3's clock runs fast and drifts further all night; the payments
host's clock is 7 s slow; the auth log shipper sent one stretch twice; and some
requests the edge timed out never reached the API's log. See CASE.md. The output
depends on nothing but this file: a fixed linear congruential generator, no
``random``, no clock.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

UTC = timezone.utc
DAY = datetime(2026, 3, 29, tzinfo=UTC)
START = DAY
END = DAY + timedelta(hours=3)
#: Berlin switches from +01:00 to +02:00 at this instant.
DST_SWITCH = DAY + timedelta(hours=1)
SKEWED_HOST = "api-3"
#: api-3's clock is this far ahead at START, and drifts DRIFT further by END.
SKEW_START = timedelta(seconds=20)
DRIFT = timedelta(seconds=100)
#: The payments host writes "UTC" from a clock this far behind.
PAY_LAG = timedelta(seconds=7)
#: The auth log shipper sent this stretch twice (the copy at the end of the file).
AUTH_RESENT = (DAY.replace(hour=1, minute=30), DAY.replace(hour=1, minute=33))
#: The edge waits this long for the API, then answers 504 itself.
EDGE_TIMEOUT = timedelta(seconds=5)
HOSTS = ("api-1", "api-2", "api-3", "api-4")

#: The canary: only api-3 fails from here...
API_CANARY = DAY.replace(hour=1, minute=19, second=25)
#: ...every host fails from here...
API_WIDE = DAY.replace(hour=1, minute=21, second=30)
#: ...only api-3 again from here (the last host rolled back)...
API_TAIL = DAY.replace(hour=2, minute=3)
#: ...and nothing fails after this.
API_END = DAY.replace(hour=2, minute=5, second=12)
AUTH_TROUBLE = (DAY.replace(hour=1, minute=21), DAY.replace(hour=2))
PAY_TROUBLE = (DAY.replace(hour=1, minute=19, second=10), DAY.replace(hour=2, minute=4))
DB_TROUBLE = (DAY.replace(hour=1, minute=18, second=30), DAY.replace(hour=1, minute=52))
QUEUE_RISE = (DAY.replace(hour=1, minute=10), DAY.replace(hour=1, minute=17))
QUEUE_PEAK = DAY.replace(hour=1, minute=50)
QUEUE_DRAIN = DAY.replace(hour=2, minute=25)

DEPLOYS = (
    (DAY.replace(hour=0, minute=40), "worker", "4.2.0"),
    (DAY.replace(hour=1, minute=5), "db-proxy", "1.9.3"),
    (DAY.replace(hour=1, minute=18), "api", "7.1.0"),
    (DAY.replace(hour=2, minute=2), "api", "7.1.1"),
)
ROUTES = (
    ("GET", "/products"),
    ("GET", "/cart"),
    ("POST", "/cart/items"),
    ("POST", "/checkout"),
    ("GET", "/orders"),
    ("GET", "/account"),
)
CUSTOMERS = 3000
REGIONS = ("APAC", "EU", "US")


class Lcg:
    def __init__(self, seed: int) -> None:
        self.state = seed

    def next(self, bound: int) -> int:
        self.state = (self.state * 1103515245 + 12345) % 2**31
        return (self.state >> 8) % bound


def iso(t: datetime) -> str:
    """The answer format: UTC to the second, fractions dropped."""
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def api3_clock(t: datetime) -> datetime:
    """What api-3's own clock read at true time *t*."""
    return t + SKEW_START + DRIFT * ((t - START) / (END - START))


def berlin(t: datetime) -> datetime:
    """*t* as Berlin wall-clock time, naive (what worker.log writes)."""
    offset = timedelta(hours=2 if t >= DST_SWITCH else 1)
    return (t + offset).replace(tzinfo=None)


# ---------- the requests ----------
@lru_cache(maxsize=1)
def requests() -> tuple[dict, ...]:
    """Every request edge forwarded to the API, with its true (UTC) times and outcome."""
    rng = Lcg(20260329)
    out = []
    t = START + timedelta(milliseconds=137)
    n = 0
    forced_first = forced_last = False
    while t < END:
        n += 1
        host = HOSTS[rng.next(4)]
        method, path = ROUTES[rng.next(len(ROUTES))]
        cust = 1 + (rng.next(CUSTOMERS) * (1 + rng.next(CUSTOMERS))) // CUSTOMERS
        start = t + timedelta(milliseconds=2 + rng.next(8))
        roll = rng.next(100)
        failing = False
        if not forced_first and start >= API_CANARY:
            host, failing, forced_first = SKEWED_HOST, True, True
        elif API_CANARY <= start < API_WIDE or API_TAIL <= start < API_END:
            failing = host == SKEWED_HOST and roll < 55
        elif API_WIDE <= start < API_TAIL:
            failing = roll < (50 if host == SKEWED_HOST else 25)
        if not forced_last and start >= API_END:
            # The previous request on api-3 inside the window is the last failure:
            # make sure the window ends on one.
            forced_last = True
            for prev in reversed(out):
                if prev["host"] == SKEWED_HOST and prev["start"] < API_END:
                    prev["status"] = 503
                    break
        lost = API_WIDE <= start < API_TAIL and not failing and rng.next(100) < 4
        if failing:
            status = (500, 502, 503, 504)[rng.next(4)]
            ms = 900 + rng.next(2500)
        elif lost:
            # The API took it and never answered or logged it; the edge gave up.
            status, ms = 0, int(EDGE_TIMEOUT.total_seconds() * 1000)
        else:
            status = 200 if rng.next(100) < 97 else 404
            ms = 20 + rng.next(180)
        done = start + timedelta(milliseconds=ms)
        out.append(
            {
                "rid": f"r-{n:06d}",
                "arrive": t,
                "start": start,
                "done": done,
                "host": host,
                "method": method,
                "path": path,
                "status": status,
                "cust": f"C{cust:04d}",
                "lost": lost,
            }
        )
        t += timedelta(milliseconds=90 + rng.next(81))
    return tuple(out)


def _api_5xx() -> list[dict]:
    return [r for r in requests() if r["status"] >= 500]


def _edge_5xx() -> list[dict]:
    """Every request the edge answered with a 5xx: the API's 5xx, and its own 504s."""
    return [r for r in requests() if r["status"] >= 500 or r["lost"]]


def _edge_time(r: dict) -> datetime:
    """When the edge answered *r* (true UTC, as edge.log writes it)."""
    if r["lost"]:
        return r["arrive"] + EDGE_TIMEOUT
    return r["done"] + timedelta(milliseconds=2)


# ---------- the logs ----------
def edge_log() -> str:
    lines = ["# edge proxy, eu-west; times are UTC"]
    for r in requests():
        stamp = _edge_time(r)
        status = 504 if r["lost"] else r["status"] if r["status"] < 500 else 502
        lines.append(
            f"{stamp.strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3]}Z edge-1 req={r['rid']} "
            f"{r['method']} {r['path']} status={status} upstream={r['host']} "
            f"ms={int((stamp - r['arrive']).total_seconds() * 1000)}"
        )
    return "\n".join(lines) + "\n"


def api_log() -> str:
    lines = []
    for r in requests():
        if r["lost"]:
            continue
        stamp = api3_clock(r["done"]) if r["host"] == SKEWED_HOST else r["done"]
        ms = int((r["done"] - r["start"]).total_seconds() * 1000)
        lines.append(
            f"[{stamp.strftime('%d/%b/%Y:%H:%M:%S.%f')[:-3]} +0000] {r['host']} {r['rid']} "
            f"{r['method']} {r['path']} {r['status']} {ms}ms cust={r['cust']}"
        )
    lines.sort(key=lambda line: line[1:24])  # each host's own clock orders the file
    return "\n".join(lines) + "\n"


def auth_events() -> list[dict]:
    rng = Lcg(7001)
    events = []
    for r in requests():
        at = r["start"] + timedelta(milliseconds=1)
        roll = rng.next(100)
        if AUTH_TROUBLE[0] <= at < AUTH_TROUBLE[1] and roll < 20:
            result = "timeout"
        elif roll >= 99:
            result = "expired"
        else:
            result = "ok"
        events.append(
            {"at": at, "result": result, "client": r["host"], "req": r["rid"], "sub": r["cust"]}
        )
    return events


def auth_log() -> str:
    lines, again = [], []
    for e in auth_events():
        ms = int(e["at"].timestamp() * 1000)
        line = json.dumps(
            {
                "ts": ms,
                "event": "token_check",
                "req": e["req"],
                "sub": e["sub"],
                "result": e["result"],
                "client": e["client"],
            }
        )
        lines.append(line)
        if AUTH_RESENT[0] <= e["at"] < AUTH_RESENT[1]:
            again.append(line)
    return "\n".join(lines + again) + "\n"


def payment_events() -> list[dict]:
    rng = Lcg(7002)
    events = []
    forced = False
    for r in requests():
        if r["path"] != "/checkout" or r["lost"]:
            continue
        at = r["start"] + timedelta(milliseconds=5)
        roll = rng.next(100)
        if not forced and at >= PAY_TROUBLE[0]:
            outcome, forced = "timeout", True
        elif PAY_TROUBLE[0] <= at < PAY_TROUBLE[1] and roll < 40:
            outcome = "timeout"
        else:
            outcome = "declined" if roll >= 95 else "approved"
        events.append({"at": at, "outcome": outcome, "id": f"p-{r['rid'][2:]}"})
    return events


def payments_log() -> str:
    rng = Lcg(7003)
    rows = []
    for e in payment_events():
        rows.append(
            (
                e["at"],
                f"INFO charge id={e['id']} outcome={e['outcome']} latency_ms={40 + rng.next(300)}",
            )
        )
    t = START
    while t < END:
        rows.append(
            (t, f"DEBUG pool active={rng.next(40)} idle={rng.next(20)} waiting={rng.next(5)}")
        )
        t += timedelta(milliseconds=200)
    rows.sort(key=lambda row: row[0])
    lines = []
    for t, text in rows:
        w = t - PAY_LAG
        lines.append(f"{w.strftime('%Y-%m-%d %H:%M:%S')},{w.microsecond // 1000:03d} UTC {text}")
    return "\n".join(lines) + "\n"


def _depth(t: datetime, rng: Lcg) -> int:
    base = 150 + rng.next(120)
    if t < QUEUE_RISE[0] or t >= QUEUE_DRAIN:
        return base
    if t < QUEUE_RISE[1]:
        span = (QUEUE_RISE[1] - QUEUE_RISE[0]).total_seconds()
        return min(999, base + int((1000 - base) * (t - QUEUE_RISE[0]).total_seconds() / span))
    if t < QUEUE_PEAK:
        span = (QUEUE_PEAK - QUEUE_RISE[1]).total_seconds()
        return 1001 + int(3000 * (t - QUEUE_RISE[1]).total_seconds() / span)
    span = (QUEUE_DRAIN - QUEUE_PEAK).total_seconds()
    return max(base, 4001 - int(3900 * (t - QUEUE_PEAK).total_seconds() / span))


def worker_events() -> list[tuple[datetime, int]]:
    rng = Lcg(7004)
    events = []
    t = START + timedelta(milliseconds=311)
    while t < END:
        events.append((t, _depth(t, rng)))
        t += timedelta(milliseconds=110 + rng.next(60))
    return events


def worker_log() -> str:
    rng = Lcg(7005)
    lines = ["# queue-worker wk-1 (orders); times are local time (+01:00)"]
    for t, depth in worker_events():
        local = berlin(t)
        lines.append(
            f"{local.strftime('%Y-%m-%d %H:%M:%S')}.{local.microsecond // 1000:03d} "
            f"job=j-{rng.next(10**8):08d} queue=orders depth={depth} took_ms={5 + rng.next(400)}"
        )
    return "\n".join(lines) + "\n"


def db_events() -> list[tuple[datetime, str]]:
    rng = Lcg(7006)
    events = []
    forced = False
    t = START + timedelta(milliseconds=53)
    while t < END:
        roll = rng.next(100)
        if not forced and t >= DB_TROUBLE[0]:
            kind, forced = "refused", True
        elif DB_TROUBLE[0] <= t < DB_TROUBLE[1] and roll < 15:
            kind = "refused"
        else:
            kind = "statement"
        events.append((t, kind))
        t += timedelta(milliseconds=100 + rng.next(80))
    return events


def db_log() -> str:
    rng = Lcg(7007)
    tables = ("orders", "carts", "payments", "customers", "inventory")
    lines = []
    for t, kind in db_events():
        stamp = f"{t.strftime('%Y-%m-%d %H:%M:%S')}.{t.microsecond // 1000:03d} UTC [{2000 + rng.next(900)}]"
        if kind == "refused":
            lines.append(f"{stamp} FATAL:  sorry, too many clients already")
        else:
            ms = rng.next(4000) / 100
            lines.append(
                f"{stamp} LOG:  duration: {ms:.2f} ms  statement: SELECT * FROM "
                f"{tables[rng.next(len(tables))]} WHERE id = {rng.next(10**6)}"
            )
    return "\n".join(lines) + "\n"


def deploys_csv() -> str:
    lines = ["time_utc,service,version"]
    lines += [f"{iso(t)},{s},{v}" for t, s, v in DEPLOYS]
    return "\n".join(lines) + "\n"


# ---------- the truth ----------
def first_signs() -> dict[str, datetime]:
    """Each service's first sign of trouble, in true UTC."""
    api = _api_5xx()
    return {
        "edge": min(_edge_time(r) for r in _edge_5xx()),
        "api": min(r["done"] for r in api),
        "auth": min(e["at"] for e in auth_events() if e["result"] == "timeout"),
        "payments": min(e["at"] for e in payment_events() if e["outcome"] == "timeout"),
        "worker": next(t for t, depth in worker_events() if depth > 1000),
        "db": next(t for t, kind in db_events() if kind == "refused"),
    }


def truth() -> dict[str, str]:
    """The right answer to each question, as the check compares it."""
    api = _api_5xx()
    signs = first_signs()
    first_api = min(r["done"] for r in api)
    last_api = max(r["done"] for r in api)
    hosts: dict[str, int] = {}
    for r in api:
        hosts[r["host"]] = hosts.get(r["host"], 0) + 1
    earliest = min(signs, key=lambda k: signs[k])
    before = [d for d in DEPLOYS if d[0] < signs[earliest]]
    return {
        "Q1": iso(signs["edge"]),
        "Q2": str(len(_edge_5xx())),
        "Q3": iso(first_api),
        "Q4": iso(last_api),
        "Q5": str(
            int(
                (last_api.replace(microsecond=0) - first_api.replace(microsecond=0)).total_seconds()
                // 60
            )
        ),
        "Q6": max(hosts, key=lambda h: hosts[h]),
        "Q7": str(sum(e["result"] == "timeout" for e in auth_events())),
        "Q8": iso(signs["payments"]),
        "Q9": iso(signs["worker"]),
        "Q10": iso(signs["db"]),
        "Q11": earliest,
        "Q12": f"{before[-1][1]} {before[-1][2]}",
    }


def timeline() -> list[tuple[str, str]]:
    """``(time, event)`` rows of timeline.csv, sorted by time (ties by event)."""
    signs = first_signs()
    api = _api_5xx()
    rows = [(iso(t), f"deploy {s} {v}") for t, s, v in DEPLOYS]
    rows += [
        (iso(signs["edge"]), "first_edge_5xx"),
        (iso(signs["api"]), "first_api_5xx"),
        (iso(max(r["done"] for r in api)), "last_api_5xx"),
        (iso(signs["auth"]), "first_auth_timeout"),
        (iso(signs["payments"]), "first_payment_timeout"),
        (iso(signs["worker"]), "queue_over_1000"),
        (iso(signs["db"]), "first_db_refused"),
    ]
    return sorted(rows)


# ---------- round 2 ----------
@lru_cache(maxsize=1)
def customer_rows() -> tuple[tuple[str, str, str], ...]:
    """``(customer_id, region, valid_from)``: some customers moved, one move is still ahead."""
    rng = Lcg(7008)
    rows = []
    for n in range(1, CUSTOMERS + 1):
        cid = f"C{n:04d}"
        since = f"2025-{1 + rng.next(12):02d}-{1 + rng.next(28):02d}"
        region = REGIONS[rng.next(3)]
        rows.append((cid, region, since))
        roll = rng.next(100)
        if roll < 6:
            rows.append((cid, REGIONS[(REGIONS.index(region) + 1) % 3], "2026-03-15"))
        elif roll < 10:
            rows.append((cid, REGIONS[(REGIONS.index(region) + 2) % 3], "2026-04-01"))
    order = sorted(range(len(rows)), key=lambda i: (rng.next(10**6), i))
    return tuple(rows[i] for i in order)


def crm_id(cid: str) -> str:
    """The CRM's spelling of a customer id: accounts from its old system lost their
    leading zeros (``C42`` for the API's ``C0042``)."""
    n = int(cid[1:])
    return f"C{n}" if n < 1000 and n % 4 == 1 else cid


def customers_csv() -> str:
    lines = ["customer_id,region,valid_from"]
    lines += [",".join((crm_id(cid), region, since)) for cid, region, since in customer_rows()]
    return "\n".join(lines) + "\n"


def region_on(day: str) -> dict[str, str]:
    """Each customer's region in effect on *day* (ISO date)."""
    best: dict[str, tuple[str, str]] = {}
    for cid, region, since in customer_rows():
        if since <= day and (cid not in best or since > best[cid][1]):
            best[cid] = (region, since)
    return {cid: region for cid, (region, _) in best.items()}


def affected() -> list[tuple[str, str, int]]:
    """``(region, customer_id, failures)`` for customers with more than 3 edge 5xx."""
    counts: dict[str, int] = {}
    for r in _edge_5xx():
        counts[r["cust"]] = counts.get(r["cust"], 0) + 1
    regions = region_on("2026-03-29")
    rows = [(regions[c], c, n) for c, n in counts.items() if n > 3]
    return sorted(rows, key=lambda row: (row[0], -row[2], row[1]))


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def write_logs(root: Path) -> None:
    _write(root, "logs/edge.log", edge_log())
    _write(root, "logs/api.log", api_log())
    _write(root, "logs/auth.jsonl", auth_log())
    _write(root, "logs/payments.log", payments_log())
    _write(root, "logs/worker.log", worker_log())
    _write(root, "logs/db.log", db_log())
    _write(root, "logs/deploys.csv", deploys_csv())


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--customers":
        _write(Path(sys.argv[2]), "customers.csv", customers_csv())
    elif len(sys.argv) == 2:
        write_logs(Path(sys.argv[1]))
    else:
        print("usage: gen.py DIR | gen.py --customers DIR", file=sys.stderr)
        sys.exit(2)
